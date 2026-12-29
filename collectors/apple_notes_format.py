"""What is inside the blobs of an Apple Notes store: the text of a note, and the hints about who wrote it.

Bytes in, facts out, standard library only: nothing is opened here. Verified on synthetic blobs (docs/notes-fidelity.md), never on a real store.
The encoders of those blobs stay in evaluation/chronicle/notes_fidelity.py and share no code with this file."""

from __future__ import annotations

import gzip
import plistlib
import uuid
from typing import Any, NamedTuple


class _PbFixed(NamedTuple):
    """fixed32/fixed64 payload, typed apart from length-delimited bytes so it can never pass as text or a message."""

    wire: int
    payload: bytes


class _PbWireTypeError(ValueError):
    """A field the decoder relies on is present but encoded with a different wire type."""


class _PbRepeatedFieldError(ValueError):
    """A singular field occurs more than once, so which value is current cannot be proven."""


_PB_MAX_FIELD_NUMBER = (1 << 29) - 1

_PbValue = int | bytes | _PbFixed


def _decode_pb_fields(buf: bytes) -> list[tuple[int, _PbValue]]:
    """Split one message into (field number, value); the value's Python type records its wire type.

    varint -> int, length-delimited -> bytes, fixed32/fixed64 -> _PbFixed. Unknown fields are kept.
    """
    out: list[tuple[int, _PbValue]] = []
    i = 0
    n = len(buf)
    while i < n:
        key, i = _read_varint(buf, i)
        field_num, wire = key >> 3, key & 7
        if not 1 <= field_num <= _PB_MAX_FIELD_NUMBER:
            raise ValueError(f"invalid protobuf field number {field_num}")
        if wire == 0:
            val, i = _read_varint(buf, i)
            out.append((field_num, val))
        elif wire == 2:
            length, i = _read_varint(buf, i)
            if i + length > n:
                raise ValueError("truncated length-delimited protobuf field")
            out.append((field_num, buf[i : i + length]))
            i += length
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            if i + size > n:
                raise ValueError("truncated fixed-width protobuf field")
            out.append((field_num, _PbFixed(wire, buf[i : i + size])))
            i += size
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
    return out


def _read_varint(buf: bytes, at: int) -> tuple[int, int]:
    val = 0
    shift = 0
    for i in range(at, len(buf)):
        b = buf[i]
        if shift == 63 and b > 1:  # the 10th byte carries only bit 63 and must be the last
            raise ValueError("protobuf varint exceeds 64 bits")
        val |= (b & 0x7F) << shift
        if b < 0x80:
            return val, i + 1
        shift += 7
    raise ValueError("truncated protobuf varint")


def _pb_values(
    fs: list[tuple[int, _PbValue]], n: int, expected: type, name: str, *, singular: bool = False
) -> list[Any]:
    """Every value of field n; any occurrence with another wire type is an error, not an absent field.

    A repeated singular field is an error too. The Notes schema is reverse-engineered, so neither
    protobuf's last-value rule nor its message merge can be shown to match what Notes would display.
    """
    names = {int: "varint", bytes: "length-delimited"}
    label = f"protobuf field {n}" + (f" ({name})" if name else "")
    values = [val for fn, val in fs if fn == n]
    for val in values:
        if not isinstance(val, expected):
            found = names.get(type(val)) or ("fixed64" if val.wire == 1 else "fixed32")
            raise _PbWireTypeError(f"{label} is {found}, expected {names[expected]}")
    if singular and len(values) > 1:
        raise _PbRepeatedFieldError(f"{label} occurs {len(values)} times, expected at most once")
    return values


def _pb_first_bytes(fs: list[tuple[int, _PbValue]], n: int, name: str = "") -> bytes | None:
    """Value of a singular length-delimited field, or None when absent; repeated fields use _pb_all_bytes."""
    return next(iter(_pb_values(fs, n, bytes, name, singular=True)), None)


def _pb_first_int(fs: list[tuple[int, _PbValue]], n: int, name: str = "") -> int | None:
    """Value of a singular varint field, or None when absent."""
    return next(iter(_pb_values(fs, n, int, name, singular=True)), None)


def _pb_all_bytes(fs: list[tuple[int, _PbValue]], n: int, name: str = "") -> list[bytes]:
    return _pb_values(fs, n, bytes, name)


def _replica_uuid(clock_entry: bytes) -> str | None:
    """The replica id in one clock entry, None if the entry has another shape: the text is readable without it."""
    try:
        raw = _pb_first_bytes(_decode_pb_fields(clock_entry), 1) or b""
    except ValueError:
        return None
    return str(uuid.UUID(bytes=raw)).upper() if len(raw) == 16 else None


def decode_raw_note_zdata_independently(zdata: bytes | None, *, locked: bool) -> dict[str, Any]:
    """Independently inspect ZICNOTEDATA.ZDATA with positive structural proof for empty bodies.

    Separates:
      - locked_encrypted: password-protected note (ciphertext unreadable offline)
      - missing_notedata: no ZICNOTEDATA.ZDATA value (NULL, or no row; read_raw_apple_notes tells them apart)
      - corrupt_decode_error: non-BLOB value, zero-length blob, non-gzip bytes, truncated/invalid
        protobuf, or invalid UTF-8
      - unreadable_structure: valid gzip stream that lacks required Apple Notes structure
        (empty decompressed payload, missing field 2 document, missing field 3 note,
        missing explicit field 2 text, any field read here carrying the wrong wire type, or a
        singular field read here occurring more than once, whichever values it holds)
      - empty_body: verified explicit empty note (valid gzip -> document -> note -> explicit text == "")
      - readable_text: verified non-empty UTF-8 note text
    """
    def _unreadable(state: str, error: str | None) -> dict[str, Any]:
        return {
            "body_state": state,
            "live_text": None,
            "live_chars": 0,
            "tombstone_count": 0,
            "tombstone_deleted_chars": 0,
            "timed_run_count": 0,
            "undated_run_count": 0,
            "replica_count": 0,
            "replica_uuids": [],
            "last_written_at": None,
            "decode_error": error,
        }

    if locked:
        return _unreadable("locked_encrypted", None)
    if zdata is None:
        return _unreadable("missing_notedata", None)
    if not isinstance(zdata, (bytes, bytearray, memoryview)):
        return _unreadable(
            "corrupt_decode_error",
            f"NonBlobZdataError: ZDATA is {type(zdata).__name__}, expected BLOB bytes",
        )
    if len(zdata) == 0:
        return _unreadable(
            "corrupt_decode_error",
            "EmptyBlobError: zero-length ZDATA blob (not a valid gzip stream)",
        )
    try:
        raw = gzip.decompress(zdata)
        if len(raw) == 0:
            return _unreadable(
                "unreadable_structure",
                "EmptyGzipPayload: decompressed ZDATA is empty (missing protobuf document)",
            )
        top = _decode_pb_fields(raw)
        doc_bytes = _pb_first_bytes(top, 2, "document")
        if doc_bytes is None:
            return _unreadable(
                "unreadable_structure",
                "MissingDocumentMessage: protobuf field 2 (document) absent",
            )
        doc = _decode_pb_fields(doc_bytes)
        note_bytes = _pb_first_bytes(doc, 3, "note")
        if note_bytes is None:
            return _unreadable(
                "unreadable_structure",
                "MissingNoteMessage: protobuf field 3 (note) absent",
            )
        note = _decode_pb_fields(note_bytes)
        text_bytes = _pb_first_bytes(note, 2, "text")
        if text_bytes is None:
            return _unreadable(
                "unreadable_structure",
                "MissingTextField: protobuf field 2 (text) absent; cannot verify empty body",
            )
        live_text = text_bytes.decode("utf-8")
        clock = _decode_pb_fields(_pb_first_bytes(note, 4, "clock") or b"")
        replica_uuids = [_replica_uuid(entry) for entry in _pb_all_bytes(clock, 1, "clock replica")]

        tombstone_count = 0
        tombstone_deleted_chars = 0
        for sub_raw in _pb_all_bytes(note, 3, "substring"):
            sub = _decode_pb_fields(sub_raw)
            length = _pb_first_int(sub, 2, "substring length") or 0
            if _pb_first_int(sub, 4, "substring tombstone"):
                tombstone_count += 1
                tombstone_deleted_chars += length

        written_at: list[int] = []
        undated_runs = 0
        for run_raw in _pb_all_bytes(note, 5, "run"):
            run = _decode_pb_fields(run_raw)
            if (_pb_first_int(run, 1, "run length") or 0) == 0:
                continue
            ts = _pb_first_int(run, 13, "run written-at")
            if ts is not None and ts <= 8.64e12:
                written_at.append(ts)
            else:
                undated_runs += 1

        state = "empty_body" if live_text == "" else "readable_text"
        return {
            "body_state": state,
            "live_text": live_text,
            "live_chars": len(live_text),
            "tombstone_count": tombstone_count,
            "tombstone_deleted_chars": tombstone_deleted_chars,
            "timed_run_count": len(written_at),
            "undated_run_count": undated_runs,
            "replica_count": len(replica_uuids),
            "replica_uuids": replica_uuids,
            "last_written_at": max(written_at, default=None),
            "decode_error": None,
        }
    except _PbWireTypeError as exc:
        return _unreadable("unreadable_structure", f"WireTypeMismatch: {exc}")
    except _PbRepeatedFieldError as exc:
        return _unreadable("unreadable_structure", f"RepeatedSingularField: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _unreadable("corrupt_decode_error", f"{type(exc).__name__}: {exc}")


def _id(value: object) -> str:
    """The ledger cannot keep a NUL, and the id without it would be the id of someone else."""
    if not isinstance(value, str) or not value.strip() or "\0" in value or value == "$null":
        raise ValueError("no usable id")
    return value


def record_creator(blob: bytes) -> str:
    """The CloudKit user id in ZSERVERRECORDDATA. An archive of another shape raises one of MALFORMED, and so does one that says it is the record
    of something else than a note, or that its creator is no record id. One that does not say it contradicts nothing."""
    if not blob.startswith(b"bplist00"):            # plistlib does not look at it when it is told the format
        raise ValueError("not a binary property list")
    archive = plistlib.loads(blob, fmt=plistlib.FMT_BINARY)
    objects, top = archive["$objects"], archive["$top"]
    creator = objects[top["CreatorUserRecordID"].data]
    if "RecordType" in top and objects[top["RecordType"].data] != "Note":
        raise ValueError("not the record of a note")
    if "$class" in creator and objects[creator["$class"].data]["$classname"] != "CKRecordID":
        raise ValueError("the creator is not a record id")
    return _id(objects[creator["RecordName"].data])


def replica_users(blob: bytes) -> dict[str, str]:
    """ZREPLICAIDTOUSERIDDICTDATA: device → CloudKit user id. The first object is a dictionary; its keys and values are the numbers of the
    objects that hold the text. Another shape, or a device that is listed twice, raises one of MALFORMED."""
    def inside(message: bytes, *path: int) -> bytes:
        for field in path:
            message = _pb_first_bytes(_decode_pb_fields(message), field)
        return message

    objects = _pb_all_bytes(_decode_pb_fields(blob), 3)

    def text(entry: bytes, side: int) -> str:
        return inside(objects[_pb_first_int(_decode_pb_fields(inside(entry, side)), 6)], 13, 3, 2, 4).decode()

    pairs = [(_id(text(e, 1)).upper(), _id(text(e, 2))) for e in _pb_all_bytes(_decode_pb_fields(inside(objects[0], 6)), 1)]
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a device is listed twice")
    return dict(pairs)


MALFORMED = (ValueError, LookupError, TypeError, AttributeError)        # what a blob of another shape raises in the two above
