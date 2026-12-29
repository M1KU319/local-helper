"""#40 Apple Notes snapshot, sharing, deleted fragments, locked notes, attachments & scan cost evaluation.

Reuses the #38 Chronicle 6caefe2 three-layer comparison harness (compare_three_layers,
resolve_action_key, find_action_key_collisions, strip_volatile_extraction_fields,
run_live_chronicle) against synthetic isolated fixtures ONLY.

Never opens or scans any real Notes, Contacts, iCloud account, or user database.

Usage:
    PYTHONPATH=. python -m evaluation.chronicle.notes_fidelity \
        --chronicle-dir /path/to/chronicle-6caefe2 \
        --write evaluation/chronicle/apple_notes_fidelity_6caefe2.json
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import plistlib
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, NamedTuple

from .harness import (
    MIN_NODE_VERSION,
    PINNED_COMMIT,
    PINNED_LICENSE,
    UPSTREAM_REPO,
    compare_three_layers,
    find_action_key_collisions,
    resolve_action_key,
    run_live_chronicle,
    strip_volatile_extraction_fields,
)

# Pinned merged #38/#39/#21 repository baseline commit on origin/main
HARNESS_BASELINE_COMMIT = "b80f220afbf955b696db1355d9252970dbdd44ba"

APPLE_EPOCH_OFFSET_SECONDS = 978_307_200

# 2025-04-01T12:00:00Z = 1743508800
NOON = 1_743_508_800
BOUNDARY_SINCE_UNIX = NOON + 100
BOUNDARY_UNTIL_UNIX = NOON + 200
BOUNDARY_SINCE_ISO = "2025-04-01T12:01:40.000Z"
BOUNDARY_UNTIL_ISO = "2025-04-01T12:03:20.000Z"

REPLICA_YOU_MAC = "AAAAAAAA-0000-4000-8000-000000000001"
REPLICA_SAM_PHONE = "BBBBBBBB-0000-4000-8000-000000000002"
REPLICA_UNKNOWN_A = "CCCCCCCC-0000-4000-8000-000000000003"
REPLICA_UNKNOWN_B = "DDDDDDDD-0000-4000-8000-000000000004"

USER_YOU = "_synth_you"
USER_SAM = "_synth_sam"

DECOY_CONTACT_ID = "DECOY-CONTACT-999"
DECOY_CONTACT_PHONE = "+1 415-555-9999"
DECOY_CONTACT_PHONE_E164 = "+14155559999"

NOTES_LOSS_CATEGORIES: dict[str, str] = {
    "deleted_text_unrecoverable_tombstone": "CRDT tombstone records deleted char length only; deleted characters are absent from raw ZDATA",
    "encrypted_or_locked_unreadable": "Password-protected note body cannot be decrypted offline; Transformer drops locked flag",
    "decode_or_parse_error_silenced": "Corrupt or structurally unreadable ZDATA/protobuf/plist coerced to null or empty string without structured error status",
    "empty_vs_unreadable_collapsed": "Transformer omits body for verified empty '' or falsely asserts '@asserts: body' on unreadable blobs coerced to ''",
    "attachment_path_only_no_bytes": "Extractor/Transformer emit local file path only without reading bytes, size, or SHA-256",
    "attachment_undownloaded_missing_file": "Cloud attachment row exists in DB but local file is absent (file=null; contentPath omitted)",
    "unauthorized_contacts_lookup_risk": "AppleNotesTransformer calls host AddressBook lookupContact() by default unless explicitly disabled",
    "author_hint_not_verified_identity": "Author comes from share metadata, replica map, or inferred local self without verified per-edit identity",
}


def unix_to_apple(unix_seconds: float) -> float:
    return unix_seconds - APPLE_EPOCH_OFFSET_SECONDS


def apple_to_unix(apple_seconds: float) -> float:
    return apple_seconds + APPLE_EPOCH_OFFSET_SECONDS


# ───────────────────────── Protobuf / NSKeyedArchiver Encoders ─────────────────────────


def _pb_varint(n: int) -> bytes:
    if n < 0:
        raise ValueError(f"negative varint unsupported: {n}")
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _pb_int(field: int, value: int) -> bytes:
    return _pb_varint(field * 8) + _pb_varint(value)


def _pb_bytes(field: int, payload: bytes) -> bytes:
    return _pb_varint(field * 8 + 2) + _pb_varint(len(payload)) + payload


def _pb_msg(field: int, *parts: bytes) -> bytes:
    return _pb_bytes(field, b"".join(parts))


def _pb_str(field: int, text: str) -> bytes:
    return _pb_bytes(field, text.encode("utf-8"))


def _uuid_bytes(uuid_str: str) -> bytes:
    return bytes.fromhex(uuid_str.replace("-", ""))


def encode_note_zdata(replicas: list[str], pieces: list[dict[str, Any]]) -> bytes:
    """Encode synthetic Apple Notes gzipped CRDT protobuf ZICNOTEDATA.ZDATA.

    Each item in `pieces` is either:
      - live text: {'text': str, 'replica': 1-based int, optional 'at', 'style', 'checked', 'weight', 'link', 'attachment'}
      - CRDT deleted-text tombstone (NO characters stored!): {'deleted': int_char_len, optional 'replica': 1-based int}
    """
    live = [p for p in pieces if not p.get("deleted")]
    substrings = [_pb_msg(3, _pb_msg(1, _pb_int(1, 0), _pb_int(2, 0)), _pb_int(2, 0))]
    for idx, piece in enumerate(pieces):
        if piece.get("deleted"):
            rep = int(piece.get("replica", 1))
            substrings.append(
                _pb_msg(
                    3,
                    _pb_msg(1, _pb_int(1, rep), _pb_int(2, 1000 + idx)),
                    _pb_int(2, int(piece["deleted"])),
                    _pb_int(4, 1),  # tombstoned flag
                )
            )
        else:
            substrings.append(
                _pb_msg(
                    3,
                    _pb_msg(1, _pb_int(1, int(piece["replica"])), _pb_int(2, idx)),
                    _pb_int(2, len(piece["text"])),
                )
            )

    clock = _pb_msg(
        4,
        *[
            _pb_msg(1, _pb_msg(1, _uuid_bytes(rep)), _pb_msg(2, _pb_int(1, 1)))
            for rep in replicas
        ],
    )

    runs: list[bytes] = []
    for piece in live:
        run_parts = [_pb_int(1, len(piece["text"]))]
        if "style" in piece:
            para_parts = [_pb_int(1, int(piece["style"]))]
            if "checked" in piece:
                para_parts.append(
                    _pb_msg(5, _pb_bytes(1, b"\x00" * 16), _pb_int(2, 1 if piece["checked"] else 0))
                )
            run_parts.append(_pb_msg(2, *para_parts))
        if piece.get("weight"):
            run_parts.append(_pb_int(5, int(piece["weight"])))
        if piece.get("link"):
            run_parts.append(_pb_str(9, str(piece["link"])))
        if piece.get("attachment"):
            run_parts.append(_pb_msg(12, _pb_str(1, str(piece["attachment"]))))
        if piece.get("at") is not None:
            run_parts.append(_pb_int(13, int(piece["at"])))
        runs.append(_pb_msg(5, *run_parts))

    note_msg = _pb_msg(
        3,
        _pb_str(2, "".join(p["text"] for p in live)),
        *substrings,
        clock,
        *runs,
    )
    raw = _pb_int(1, 0) + _pb_msg(2, _pb_int(1, 0), _pb_int(2, 0), note_msg)
    return gzip.compress(raw, mtime=0)


def encode_replica_users(pairs: list[tuple[str, str]]) -> bytes:
    """Encode synthetic ZREPLICAIDTOUSERIDDICTDATA CRDT string-to-string dictionary."""
    strings: list[str] = []

    def add_str(val: str) -> int:
        strings.append(val)
        return len(strings)

    entries = [
        _pb_msg(1, _pb_msg(1, _pb_int(6, add_str(rep))), _pb_msg(2, _pb_int(6, add_str(user))))
        for rep, user in pairs
    ]
    return b"".join(
        [
            _pb_msg(3, _pb_msg(6, *entries)),
            *[
                _pb_msg(3, _pb_msg(13, _pb_int(1, 1), _pb_msg(3, _pb_int(1, 0), _pb_msg(2, _pb_str(4, s)))))
                for s in strings
            ],
            _pb_str(4, "self"),
            _pb_str(5, "com.apple.CRDT.NSString"),
        ]
    )


def encode_keyed_archive(top: dict[str, Any]) -> bytes:
    """Encode an NSKeyedArchiver binary plist using Python's stdlib plistlib."""
    objects: list[Any] = ["$null"]
    classes: dict[str, plistlib.UID] = {}

    def push(obj: Any) -> plistlib.UID:
        objects.append(obj)
        return plistlib.UID(len(objects) - 1)

    def class_of(name: str) -> plistlib.UID:
        if name not in classes:
            classes[name] = push({"$classname": name, "$classes": [name, "NSObject"]})
        return classes[name]

    def add(value: Any) -> plistlib.UID:
        if value is None:
            return plistlib.UID(0)
        if isinstance(value, str):
            return push(value)
        if isinstance(value, list):
            return push({"NS.objects": [add(v) for v in value], "$class": class_of("NSArray")})
        if isinstance(value, dict):
            cls = value["$class"]
            body = {k: add(v) for k, v in value.items() if k != "$class"}
            body["$class"] = class_of(cls)
            return push(body)
        raise TypeError(f"unsupported NSKeyedArchiver value: {type(value)}")

    archive = {
        "$version": 100_000,
        "$archiver": "NSKeyedArchiver",
        "$top": {k: add(v) for k, v in top.items()},
        "$objects": objects,
    }
    return plistlib.dumps(archive, fmt=plistlib.FMT_BINARY)


def encode_cloud_record(creator: str) -> bytes:
    return encode_keyed_archive(
        {
            "RecordType": "Note",
            "CreatorUserRecordID": {"$class": "CKRecordID", "RecordName": creator},
        }
    )


def encode_cloud_share(people: list[dict[str, Any]]) -> bytes:
    participants = []
    for p in people:
        name_comp = None
        if p.get("given") or p.get("family"):
            name_comp = {
                "$class": "NSPersonNameComponents",
                "NS.nameComponentsPrivate": {
                    "$class": "_NSPersonNameComponentsData",
                    "NS.givenName": p.get("given"),
                    "NS.familyName": p.get("family"),
                },
            }
        participants.append(
            {
                "$class": "CKShareParticipant",
                "UserIdentity": {
                    "$class": "CKUserIdentity",
                    "UserRecordID": (
                        {"$class": "CKRecordID", "RecordName": p["id"]} if p.get("id") else None
                    ),
                    "NameComponents": name_comp,
                    "LookupInfo": {
                        "$class": "CKUserIdentityLookupInfo",
                        "EmailAddress": p.get("email"),
                        "PhoneNumber": p.get("phone"),
                    },
                },
            }
        )
    return encode_keyed_archive({"RecordType": "cloudkit.share", "Participants": participants})


# ───────────────────────── Independent Raw Decoders (Python) ─────────────────────────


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


def read_raw_apple_notes(db_path: Path) -> dict[str, Any]:
    """Independently inspect NoteStore.sqlite without reusing Chronicle's Extractor queries.

    Derives the authoritative ICNote count and PK set directly from ZICCLOUDSYNCINGOBJECT
    first (zero joins), then attaches ZICNOTEDATA, folder, account, raw attachments, and
    real on-disk attachment byte/SHA-256 presence.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        entities = {
            r["Z_NAME"]: r["Z_ENT"]
            for r in conn.execute("SELECT Z_NAME, Z_ENT FROM Z_PRIMARYKEY").fetchall()
        }
        note_ent = entities["ICNote"]
        att_ent = entities["ICAttachment"]

        direct_count = conn.execute(
            "SELECT COUNT(*) AS n FROM ZICCLOUDSYNCINGOBJECT WHERE Z_ENT = ?",
            (note_ent,),
        ).fetchone()["n"]
        direct_pks = [
            r["Z_PK"]
            for r in conn.execute(
                "SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT WHERE Z_ENT = ? ORDER BY Z_PK ASC",
                (note_ent,),
            ).fetchall()
        ]
        if len(direct_pks) != direct_count:
            raise AssertionError(f"Direct ICNote count mismatch: {direct_count} vs {len(direct_pks)}")

        note_rows = conn.execute(
            """
            SELECT n.Z_PK AS pk, n.ZIDENTIFIER AS id, n.ZMARKEDFORDELETION AS marked_for_deletion,
                   n.ZTITLE1 AS title, n.ZCREATIONDATE3 AS created_apple,
                   n.ZMODIFICATIONDATE1 AS modified_apple, n.ZISPASSWORDPROTECTED AS locked,
                   n.ZISPINNED AS pinned, f.ZIDENTIFIER AS folder_id, f.ZTITLE2 AS folder_title,
                   f.ZFOLDERTYPE AS folder_type, f.ZZONEOWNERNAME AS folder_owner,
                   a.ZIDENTIFIER AS account_id, a.ZUSERRECORDNAME AS account_user,
                   CASE WHEN d.ZNOTE IS NULL THEN 'absent' ELSE typeof(d.ZDATA) END AS zdata_storage,
                   -- TEXT is never a valid body; reading it could raise on non-UTF-8 and abort the whole scan
                   CASE typeof(d.ZDATA) WHEN 'text' THEN '' ELSE d.ZDATA END AS zdata,
                   n.ZREPLICAIDTOUSERIDDICTDATA AS replica_users_blob,
                   n.ZSERVERRECORDDATA AS server_record_blob,
                   n.ZSERVERSHAREDATA AS server_share_blob
            FROM ZICCLOUDSYNCINGOBJECT n
            LEFT JOIN ZICNOTEDATA d ON d.ZNOTE = n.Z_PK
            LEFT JOIN ZICCLOUDSYNCINGOBJECT f ON f.Z_PK = n.ZFOLDER
            LEFT JOIN ZICCLOUDSYNCINGOBJECT a ON a.Z_PK = n.ZACCOUNT7
            WHERE n.Z_ENT = ?
            ORDER BY n.Z_PK ASC
            """,
            (note_ent,),
        ).fetchall()

        joined_pks = [r["pk"] for r in note_rows]
        if joined_pks != direct_pks:
            raise AssertionError(f"Joined ICNote PK set diverged: {direct_pks} vs {joined_pks}")

        att_rows = conn.execute(
            """
            SELECT a.Z_PK AS pk, a.ZNOTE AS note_pk, a.ZIDENTIFIER AS id,
                   a.ZMARKEDFORDELETION AS marked_for_deletion, a.ZTYPEUTI AS uti,
                   a.ZTITLE AS title, m.ZIDENTIFIER AS media_id,
                   m.ZGENERATION1 AS generation, m.ZFILENAME AS filename,
                   a.ZFALLBACKIMAGEGENERATION AS fallback_image_gen,
                   a.ZFALLBACKPDFGENERATION AS fallback_pdf_gen,
                   acct.ZIDENTIFIER AS account_id
            FROM ZICCLOUDSYNCINGOBJECT a
            LEFT JOIN ZICCLOUDSYNCINGOBJECT m ON m.Z_PK = a.ZMEDIA
            LEFT JOIN ZICCLOUDSYNCINGOBJECT acct ON acct.Z_PK = a.ZACCOUNT1
            WHERE a.Z_ENT = ?
            ORDER BY a.Z_PK ASC
            """,
            (att_ent,),
        ).fetchall()

        base_dir = db_path.parent
        attachments_by_note: dict[int, list[dict[str, Any]]] = {}
        all_attachments: list[dict[str, Any]] = []
        for ar in att_rows:
            uti = ar["uti"] or ""
            expected_rel: str | None = None
            if uti in ("com.apple.paper", "com.apple.drawing.2", "com.apple.drawing"):
                if ar["account_id"] and ar["fallback_image_gen"]:
                    expected_rel = f"Accounts/{ar['account_id']}/FallbackImages/{ar['id']}/{ar['fallback_image_gen']}/FallbackImage.png"
            elif uti.startswith("com.apple.paper.doc"):
                if ar["account_id"] and ar["fallback_pdf_gen"]:
                    expected_rel = f"Accounts/{ar['account_id']}/FallbackPDFs/{ar['id']}/{ar['fallback_pdf_gen']}/FallbackPDF.pdf"
            elif ar["account_id"] and ar["media_id"] and ar["generation"] and ar["filename"]:
                expected_rel = f"Accounts/{ar['account_id']}/Media/{ar['media_id']}/{ar['generation']}/{ar['filename']}"

            disk_exists = False
            byte_size: int | None = None
            sha256: str | None = None
            if expected_rel is not None:
                full = base_dir / expected_rel
                if full.is_file():
                    disk_exists = True
                    raw_bytes = full.read_bytes()
                    byte_size = len(raw_bytes)
                    sha256 = hashlib.sha256(raw_bytes).hexdigest()

            att_item = {
                "id": ar["id"],
                "note_pk": ar["note_pk"],
                "marked_for_deletion": bool(ar["marked_for_deletion"] or 0),
                "uti": ar["uti"],
                "title": ar["title"],
                "expected_relative_path": expected_rel,
                "file_exists_on_disk": disk_exists,
                "byte_size": byte_size,
                "sha256": sha256,
                "is_undownloaded_cloud_placeholder": expected_rel is not None and not disk_exists,
            }
            all_attachments.append(att_item)
            attachments_by_note.setdefault(ar["note_pk"], []).append(att_item)

        notes: list[dict[str, Any]] = []
        for nr in note_rows:
            locked = bool(nr["locked"] or 0)
            decoded = decode_raw_note_zdata_independently(nr["zdata"], locked=locked)
            notes.append(
                {
                    "pk": nr["pk"],
                    "id": nr["id"],
                    "title": nr["title"],
                    "marked_for_deletion": bool(nr["marked_for_deletion"] or 0),
                    "created_apple": nr["created_apple"],
                    "modified_apple": nr["modified_apple"],
                    "locked": locked,
                    "pinned": bool(nr["pinned"] or 0),
                    "folder_id": nr["folder_id"],
                    "folder_title": nr["folder_title"],
                    "folder_trash": (nr["folder_type"] == 1),
                    "folder_owner": nr["folder_owner"],
                    "has_server_record": nr["server_record_blob"] is not None,
                    "has_server_share": nr["server_share_blob"] is not None,
                    "has_replica_map": nr["replica_users_blob"] is not None,
                    # absent (no ZICNOTEDATA row) | null | blob | integer | real | text
                    "raw_zdata_storage": nr["zdata_storage"],
                    "raw_zdata_bytes": len(nr["zdata"]) if nr["zdata_storage"] == "blob" else None,
                    "raw_body_analysis": decoded,
                    "raw_attachments": attachments_by_note.get(nr["pk"], []),
                }
            )
        return {
            "direct_note_count": direct_count,
            "direct_note_pks": direct_pks,
            "notes": notes,
            "attachments": all_attachments,
        }
    finally:
        conn.close()


def classify_apple_notes_skip_reason(raw_row: dict[str, Any]) -> str | None:
    if raw_row.get("marked_for_deletion"):
        return "filtered_at_extractor:marked_for_deletion"
    if raw_row.get("created_apple") is None:
        return "filtered_at_extractor:null_creation_date"
    return None


def analyze_apple_notes_row_losses(
    raw: dict[str, Any],
    ext_data: dict[str, Any],
    actions: list[dict[str, Any]],
) -> list[str]:
    """Apple Notes-specific three-layer loss & distinction checks plugged into #38's compare_three_layers."""
    losses: list[str] = []
    body_info = raw["raw_body_analysis"]
    bstate = body_info["body_state"]

    # 1. Deleted text CRDT tombstones (unrecoverable characters)
    if body_info["tombstone_count"] > 0:
        losses.append(
            f"deleted_text_unrecoverable_tombstone:{body_info['tombstone_count']}_spans_"
            f"{body_info['tombstone_deleted_chars']}_chars"
        )

    # 2. Empty vs locked vs corrupt vs unreadable_structure vs missing distinctions,
    #    keyed off the ACTUAL value emitted by the Extractor (null vs empty_string vs non_empty_string).
    ext_body = ext_data.get("body")
    if ext_body is None:
        emitted_kind = "null"
    elif ext_body == "":
        emitted_kind = "empty_string"
    else:
        emitted_kind = "non_empty_string"

    if bstate == "locked_encrypted":
        losses.append(f"encrypted_or_locked_unreadable:password_protected_emitted_{emitted_kind}")
    elif bstate == "corrupt_decode_error":
        losses.append(f"decode_or_parse_error_silenced:corrupt_zdata_emitted_{emitted_kind}")
    elif bstate == "unreadable_structure":
        if ext_body == "":
            losses.append("decode_or_parse_error_silenced:unreadable_structure_coerced_to_empty_string")
        else:
            losses.append(f"decode_or_parse_error_silenced:unreadable_structure_emitted_{emitted_kind}")
    elif bstate == "missing_notedata":
        losses.append(f"field_dropped_at_extractor:missing_notedata_row_emitted_{emitted_kind}")
    elif bstate == "empty_body" and ext_body is None:
        losses.append("empty_vs_unreadable_collapsed:verified_empty_body_coerced_to_null")

    update_act = next((a for a in actions if a.get("@type") == "UpdateAction"), None)
    if update_act is not None:
        work = update_act.get("object") or {}
        if raw.get("locked") and "locked" not in work:
            losses.append("field_dropped_at_transformer:locked")
        if raw.get("pinned") and "pinned" not in work:
            losses.append("field_dropped_at_transformer:pinned")
        if raw.get("folder_trash"):
            folders = work.get("isPartOf") or []
            if not any("trash" in f for f in folders if isinstance(f, dict)):
                losses.append("field_dropped_at_transformer:folder_trash")
        if bstate == "empty_body" and "body" not in work:
            losses.append("empty_vs_unreadable_collapsed:empty_body_omitted_at_transformer")
        if bstate in ("unreadable_structure", "corrupt_decode_error", "locked_encrypted", "missing_notedata"):
            asserts = work.get("@asserts") or []
            if "body" in asserts:
                losses.append("empty_vs_unreadable_collapsed:unreadable_blob_asserted_as_empty_body_at_transformer")

    # 3. Author hints vs inferred local self
    if not raw.get("has_server_record") and (ext_data.get("creator") or {}).get("self"):
        losses.append("hardcoded_or_inferred_metadata:unsynced_creator_inferred_as_self")
    if not raw.get("has_replica_map") and (ext_data.get("lastEdit") or {}).get("author", {}).get("self"):
        losses.append("hardcoded_or_inferred_metadata:unmapped_local_edits_inferred_as_self")

    # 4. Attachment path-only vs bytes vs undownloaded cloud placeholders vs dropped non-files
    active_raw_atts = [a for a in raw.get("raw_attachments", []) if not a["marked_for_deletion"]]
    ext_atts_by_id = {a["id"]: a for a in ext_data.get("attachments", [])}
    contains_by_id = {
        m["sourceId"]: m
        for m in ((update_act or {}).get("object") or {}).get("contains", [])
        if isinstance(m, dict) and "sourceId" in m
    }
    for att in active_raw_atts:
        ext_att = ext_atts_by_id.get(att["id"])
        if att["is_undownloaded_cloud_placeholder"] and ext_att is not None and ext_att.get("file") is None:
            losses.append(f"attachment_undownloaded_missing_file:{att['id']}")
        elif att["file_exists_on_disk"] and ext_att is not None and ext_att.get("file"):
            losses.append(f"attachment_path_only_no_bytes:{att['id']}")
        if att["uti"] == "com.apple.notes.table" and att["id"] not in contains_by_id:
            losses.append(f"field_dropped_at_transformer:non_file_attachment_{att['id']}")

    return losses


# ───────────────────────── Synthetic Fixture Builders ─────────────────────────


def _init_notes_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR);
        CREATE TABLE ZICCLOUDSYNCINGOBJECT (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            ZIDENTIFIER VARCHAR,
            ZMARKEDFORDELETION INTEGER,
            ZTITLE1 VARCHAR,
            ZCREATIONDATE3 TIMESTAMP,
            ZMODIFICATIONDATE1 TIMESTAMP,
            ZISPASSWORDPROTECTED INTEGER,
            ZISPINNED INTEGER,
            ZFOLDER INTEGER,
            ZACCOUNT7 INTEGER,
            ZREPLICAIDTOUSERIDDICTDATA BLOB,
            ZSERVERRECORDDATA BLOB,
            ZSERVERSHAREDATA BLOB,
            ZTITLE2 VARCHAR,
            ZFOLDERTYPE INTEGER,
            ZUSERRECORDNAME VARCHAR,
            ZNOTE INTEGER,
            ZTYPEUTI VARCHAR,
            ZTITLE VARCHAR,
            ZCREATIONDATE TIMESTAMP,
            ZMEDIA INTEGER,
            ZACCOUNT1 INTEGER,
            ZFILENAME VARCHAR,
            ZALTTEXT VARCHAR,
            ZTYPEUTI1 VARCHAR,
            ZNOTE1 INTEGER,
            ZZONEOWNERNAME VARCHAR,
            ZGENERATION1 VARCHAR,
            ZFALLBACKIMAGEGENERATION VARCHAR,
            ZFALLBACKPDFGENERATION VARCHAR
        );
        CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, ZNOTE INTEGER, ZDATA BLOB);
        INSERT INTO Z_PRIMARYKEY VALUES
            (5, 'ICAttachment'),
            (9, 'ICInlineAttachment'),
            (11, 'ICMedia'),
            (12, 'ICNote'),
            (14, 'ICAccount'),
            (15, 'ICFolder');
        """
    )


def _insert_obj(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    cols = list(row.keys())
    placeholders = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO ZICCLOUDSYNCINGOBJECT ({', '.join(cols)}) VALUES ({placeholders})",
        list(row.values()),
    )


def build_primary_notes_fixture(root_dir: Path) -> dict[str, Any]:
    """Build the 15-note synthetic NoteStore.sqlite + Accounts/ tree covering all #40 dimensions."""
    root_dir.mkdir(parents=True, exist_ok=True)
    db_path = root_dir / "NoteStore.sqlite"
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        _init_notes_schema(conn)
        _insert_obj(conn, {"Z_PK": 1, "Z_ENT": 14, "ZIDENTIFIER": "ACCOUNT-SYNTH-1", "ZUSERRECORDNAME": USER_YOU})
        _insert_obj(conn, {"Z_PK": 2, "Z_ENT": 15, "ZIDENTIFIER": "FOLDER-NOTES", "ZTITLE2": "Notes", "ZFOLDERTYPE": 0})
        _insert_obj(
            conn,
            {
                "Z_PK": 3,
                "Z_ENT": 15,
                "ZIDENTIFIER": "FOLDER-SHARED-SAM",
                "ZTITLE2": "Shared Project",
                "ZFOLDERTYPE": 0,
                "ZZONEOWNERNAME": USER_SAM,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 4,
                "Z_ENT": 15,
                "ZIDENTIFIER": "FOLDER-TRASH",
                "ZTITLE2": "Recently Deleted",
                "ZFOLDERTYPE": 1,
            },
        )

        def add_note(pk: int, fields: dict[str, Any], zdata: bytes | None) -> None:
            row = {"Z_PK": pk, "Z_ENT": 12, "ZACCOUNT7": 1, "ZISPASSWORDPROTECTED": 0, "ZMARKEDFORDELETION": 0, **fields}
            _insert_obj(conn, row)
            if zdata is not None:
                conn.execute("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (?, ?)", (pk, zdata))

        you_person = {"given": "Synth", "family": "Owner", "email": "owner.synth@example.test", "phone": "14155550100"}
        sam_person = {"given": "Sam", "family": "Collaborator"}

        # 1. NOTE-SHARED-EDITS: shared note with surviving text, 2 CRDT tombstones (11 + 7 chars),
        #    unaccepted invitee, downloaded JPEG (2 generations), undownloaded cloud JPEG, drawing, hashtag.
        add_note(
            10,
            {
                "ZIDENTIFIER": "NOTE-SHARED-EDITS",
                "ZTITLE1": "Shared Architecture Note",
                "ZCREATIONDATE3": unix_to_apple(NOON - 120),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 3600 + 30.375),
                "ZFOLDER": 2,
                "ZISPINNED": 1,
                "ZREPLICAIDTOUSERIDDICTDATA": encode_replica_users(
                    [(REPLICA_YOU_MAC, USER_YOU), (REPLICA_SAM_PHONE, USER_SAM)]
                ),
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
                "ZSERVERSHAREDATA": encode_cloud_share(
                    [
                        {"id": "__defaultOwner__", **you_person},
                        {"id": USER_SAM, **sam_person, "email": "sam.personal@example.test"},
                        {"id": None, "email": "pending.invite@example.test"},  # unaccepted invitee
                    ]
                ),
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC, REPLICA_SAM_PHONE],
                [
                    {"text": "Shared Architecture Note\n", "replica": 1, "at": NOON, "style": 0},
                    {"text": "Keep ", "replica": 1, "at": NOON + 60},
                    {"text": "orig", "replica": 1, "at": NOON + 60, "weight": 1},
                    {"text": "inals", "replica": 1, "at": NOON + 61, "weight": 1},
                    {"deleted": 11, "replica": 1},  # deleted fragment #1 (unrecoverable characters)
                    {"text": " in ledger.\n", "replica": 1, "at": NOON + 62},
                    {"text": "Verify snapshot", "replica": 1, "at": NOON + 120, "style": 103, "checked": True},
                    {"text": " + WAL", "replica": 2, "at": NOON + 240, "style": 103, "checked": True},
                    {"deleted": 7, "replica": 2},  # deleted fragment #2
                    {"text": "\n", "replica": 1, "at": NOON + 120, "style": 103, "checked": True},
                    {"text": "Check cloud files\n", "replica": 2, "at": NOON + 240, "style": 103, "checked": False},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 3600, "attachment": "IMG-DOWNLOADED"},
                    {"text": "\n", "replica": 1, "at": NOON + 3605},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 3605, "attachment": "IMG-CLOUD-MISSING"},
                    {"text": "\n", "replica": 1, "at": NOON + 3610},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 3610, "attachment": "DRAW-RENDERED"},
                    {"text": "\nTag ", "replica": 1, "at": NOON + 3620},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 3620, "attachment": "TAG-PROJECT"},
                ],
            ),
        )

        # 2. NOTE-PARTNER-SHARED: in Sam's shared folder, second email + phone pooled across shares,
        #    unmapped replica writing AFTER ZMODIFICATIONDATE1, table + downloaded PDF + undownloaded PDF.
        add_note(
            11,
            {
                "ZIDENTIFIER": "NOTE-PARTNER-SHARED",
                "ZTITLE1": "Partner Review",
                "ZCREATIONDATE3": unix_to_apple(NOON + 86_400),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 86_400 + 300),
                "ZFOLDER": 3,
                "ZREPLICAIDTOUSERIDDICTDATA": encode_replica_users(
                    [(REPLICA_SAM_PHONE, USER_SAM), (REPLICA_YOU_MAC, USER_YOU)]
                ),
                "ZSERVERRECORDDATA": encode_cloud_record(USER_SAM),
                "ZSERVERSHAREDATA": encode_cloud_share(
                    [
                        {
                            "id": USER_SAM,
                            **sam_person,
                            "email": "sam.work@example.test",
                            "phone": "14155550199",
                        },
                        {"id": USER_YOU, **you_person},
                    ]
                ),
            },
            encode_note_zdata(
                [REPLICA_SAM_PHONE, REPLICA_YOU_MAC, REPLICA_UNKNOWN_A],
                [
                    {"text": "Partner Review\n", "replica": 1, "at": NOON + 86_400, "style": 0},
                    {"text": "Draft notes\n", "replica": 1, "at": NOON + 86_400 + 30},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 86_400 + 40, "attachment": "TBL-1"},
                    {"text": "\n", "replica": 1, "at": NOON + 86_400 + 40},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 86_400 + 40, "attachment": "PDF-MARKUP"},
                    {"text": "\n", "replica": 1, "at": NOON + 86_400 + 45},
                    {"text": "\ufffc", "replica": 1, "at": NOON + 86_400 + 45, "attachment": "PDF-CLOUD-MISSING"},
                    {"text": "\nOwner comment\n", "replica": 2, "at": NOON + 86_400 + 250},
                    # Replica 3 is NOT in ZREPLICAIDTOUSERIDDICTDATA and wrote AFTER ZMODIFICATIONDATE1 (300)
                    {"text": "Unmapped device edit", "replica": 3, "at": NOON + 86_400 + 500},
                ],
            ),
        )

        # 3. NOTE-ALL-DELETED-SESSION: Session 1 text completely deleted (only 24-char tombstone left),
        #    only Session 2 survives, plus a soft-deleted attachment.
        add_note(
            12,
            {
                "ZIDENTIFIER": "NOTE-ALL-DELETED-SESSION",
                "ZTITLE1": "Rewritten Draft",
                "ZCREATIONDATE3": unix_to_apple(NOON + 10_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 20_000),
                "ZFOLDER": 2,
                "ZREPLICAIDTOUSERIDDICTDATA": encode_replica_users([(REPLICA_YOU_MAC, USER_YOU)]),
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC],
                [
                    {"deleted": 24, "replica": 1},  # entire earlier session wiped; zero text bytes stored
                    {"text": "Rewritten Draft\nOnly surviving paragraph", "replica": 1, "at": NOON + 20_000},
                ],
            ),
        )

        # 4. NOTE-EMPTY-VALID: genuinely empty unlocked note (valid gzipped protobuf, text == "")
        add_note(
            13,
            {
                "ZIDENTIFIER": "NOTE-EMPTY-VALID",
                "ZTITLE1": None,
                "ZCREATIONDATE3": unix_to_apple(NOON + 11_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 11_000),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            encode_note_zdata([REPLICA_YOU_MAC], []),
        )

        # 5. NOTE-LOCKED: password-protected note (ciphertext in ZDATA, ZISPASSWORDPROTECTED=1)
        add_note(
            14,
            {
                "ZIDENTIFIER": "NOTE-LOCKED",
                "ZTITLE1": "Locked Credentials Note",
                "ZCREATIONDATE3": unix_to_apple(NOON - 3600),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 14_400),
                "ZISPASSWORDPROTECTED": 1,
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            b"SYNTHETIC-CIPHERTEXT-NOT-GZIP",
        )

        # 6. NOTE-CORRUPT-ZDATA: unlocked note with corrupted non-gzip ZDATA bytes
        add_note(
            15,
            {
                "ZIDENTIFIER": "NOTE-CORRUPT-ZDATA",
                "ZTITLE1": "Corrupt Payload Note",
                "ZCREATIONDATE3": unix_to_apple(NOON + 12_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 12_500),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            b"corrupted-not-gzip-bytes",
        )

        # 7. NOTE-MISSING-DATA: unlocked note with NO row in ZICNOTEDATA (d.ZDATA IS NULL)
        add_note(
            16,
            {
                "ZIDENTIFIER": "NOTE-MISSING-DATA",
                "ZTITLE1": "Cloud Stub Without Body",
                "ZCREATIONDATE3": unix_to_apple(NOON + 13_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 13_500),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            None,
        )

        # 8. NOTE-PRE2021-UNDATED: local unsynced pre-iOS-15 note (no server record, no replica map, no writtenAt)
        add_note(
            17,
            {
                "ZIDENTIFIER": "NOTE-PRE2021-UNDATED",
                "ZTITLE1": "Legacy Undated Checklist",
                "ZCREATIONDATE3": unix_to_apple(1_577_836_800),  # 2020-01-01T00:00:00Z
                "ZMODIFICATIONDATE1": None,
                "ZFOLDER": 2,
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC],
                [
                    {"text": "Legacy Undated Checklist\n", "replica": 1, "style": 0},
                    {"text": "Old item without timestamp", "replica": 1, "style": 100},
                ],
            ),
        )

        # 9. NOTE-TRASH-FOLDER: note in Recently Deleted folder (ZFOLDERTYPE=1, ZMARKEDFORDELETION=0)
        add_note(
            18,
            {
                "ZIDENTIFIER": "NOTE-TRASH-FOLDER",
                "ZTITLE1": "Recently Deleted Note",
                "ZCREATIONDATE3": unix_to_apple(NOON + 15_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 15_500),
                "ZFOLDER": 4,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC],
                [{"text": "Recently Deleted Note\nStill in trash", "replica": 1, "at": NOON + 15_500}],
            ),
        )

        # 10. NOTE-MARKED-DELETED: ZMARKEDFORDELETION=1 (dropped by Extractor WHERE clause)
        add_note(
            19,
            {
                "ZIDENTIFIER": "NOTE-MARKED-DELETED",
                "ZTITLE1": "Marked For Deletion",
                "ZCREATIONDATE3": unix_to_apple(NOON + 16_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 16_100),
                "ZMARKEDFORDELETION": 1,
                "ZFOLDER": 2,
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC],
                [{"text": "Marked For Deletion", "replica": 1, "at": NOON + 16_100}],
            ),
        )

        # 11. NOTE-MISSING-CREATED: ZCREATIONDATE3 IS NULL (dropped by Extractor WHERE clause)
        add_note(
            20,
            {
                "ZIDENTIFIER": "NOTE-MISSING-CREATED",
                "ZTITLE1": "Null Creation Stub",
                "ZCREATIONDATE3": None,
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 17_000),
                "ZFOLDER": 2,
            },
            encode_note_zdata(
                [REPLICA_YOU_MAC],
                [{"text": "Null creation date stub", "replica": 1, "at": NOON + 17_000}],
            ),
        )

        # 12. NOTE-UNMAPPED-COLLISION: TWO distinct unmapped replicas writing at the same Unix second
        #     -> writingSessions() merges both into one null-author edit, and Transformer drops replicas UUIDs!
        add_note(
            21,
            {
                "ZIDENTIFIER": "NOTE-UNMAPPED-COLLISION",
                "ZTITLE1": "Two Unknown Devices",
                "ZCREATIONDATE3": unix_to_apple(NOON + 18_000),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 18_050),
                "ZFOLDER": 3,
                "ZREPLICAIDTOUSERIDDICTDATA": encode_replica_users([(REPLICA_YOU_MAC, USER_YOU)]),
                "ZSERVERRECORDDATA": encode_cloud_record(USER_SAM),
            },
            encode_note_zdata(
                [REPLICA_UNKNOWN_A, REPLICA_UNKNOWN_B],
                [
                    {"text": "Alpha device line\n", "replica": 1, "at": NOON + 18_050},
                    {"text": "Beta device line", "replica": 2, "at": NOON + 18_050},
                ],
            ),
        )

        # 13. NOTE-ZERO-LEN-ZDATA: zero-length ZDATA blob (b"") — must NOT be counted as verified empty
        add_note(
            22,
            {
                "ZIDENTIFIER": "NOTE-ZERO-LEN-ZDATA",
                "ZTITLE1": "Zero Length Blob Note",
                "ZCREATIONDATE3": unix_to_apple(NOON + 18_100),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 18_150),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            b"",
        )

        # 14. NOTE-EMPTY-GZIP-ZDATA: valid gzip stream decompressing to b"" (no protobuf document)
        #     -> Chronicle 6caefe2 silently coerces this to body="" and @asserts:["body",...]
        add_note(
            23,
            {
                "ZIDENTIFIER": "NOTE-EMPTY-GZIP-ZDATA",
                "ZTITLE1": "Empty Gzip Payload Note",
                "ZCREATIONDATE3": unix_to_apple(NOON + 18_200),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 18_250),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            gzip.compress(b"", mtime=0),
        )

        # 15. NOTE-UNREADABLE-NO-DOC: valid gzip of protobuf 08 00 (no field 2 document / no note / no text)
        #     -> Chronicle 6caefe2 silently coerces this to body="" and @asserts:["body",...]
        add_note(
            24,
            {
                "ZIDENTIFIER": "NOTE-UNREADABLE-NO-DOC",
                "ZTITLE1": "Missing Document Protobuf Note",
                "ZCREATIONDATE3": unix_to_apple(NOON + 18_300),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 18_350),
                "ZFOLDER": 2,
                "ZSERVERRECORDDATA": encode_cloud_record("__defaultOwner__"),
            },
            gzip.compress(bytes.fromhex("08 00"), mtime=0),
        )

        # Attachments & inline hashtags
        _insert_obj(
            conn,
            {
                "Z_PK": 30,
                "Z_ENT": 5,
                "ZIDENTIFIER": "IMG-DOWNLOADED",
                "ZNOTE": 10,
                "ZTYPEUTI": "public.jpeg",
                "ZCREATIONDATE": unix_to_apple(NOON + 3600),
                "ZMEDIA": 31,
                "ZACCOUNT1": 1,
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 31,
                "Z_ENT": 11,
                "ZIDENTIFIER": "MEDIA-DOWNLOADED",
                "ZFILENAME": "diagram.jpeg",
                "ZGENERATION1": "GEN-2",
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 32,
                "Z_ENT": 5,
                "ZIDENTIFIER": "IMG-CLOUD-MISSING",
                "ZNOTE": 10,
                "ZTYPEUTI": "public.jpeg",
                "ZTITLE": "CloudOnlyPhoto.jpeg",
                "ZCREATIONDATE": unix_to_apple(NOON + 3605),
                "ZMEDIA": 33,
                "ZACCOUNT1": 1,
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 33,
                "Z_ENT": 11,
                "ZIDENTIFIER": "MEDIA-CLOUD-MISSING",
                "ZFILENAME": "cloud-only.jpeg",
                "ZGENERATION1": "GEN-1",
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 34,
                "Z_ENT": 5,
                "ZIDENTIFIER": "DRAW-RENDERED",
                "ZNOTE": 10,
                "ZTYPEUTI": "com.apple.paper",
                "ZCREATIONDATE": unix_to_apple(NOON + 3610),
                "ZACCOUNT1": 1,
                "ZFALLBACKIMAGEGENERATION": "GEN-1",
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 35,
                "Z_ENT": 5,
                "ZIDENTIFIER": "TBL-1",
                "ZNOTE": 11,
                "ZTYPEUTI": "com.apple.notes.table",
                "ZACCOUNT1": 1,
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 36,
                "Z_ENT": 5,
                "ZIDENTIFIER": "PDF-MARKUP",
                "ZNOTE": 11,
                "ZTYPEUTI": "com.apple.paper.doc.pdf",
                "ZTITLE": "AnnotatedSpec.pdf",
                "ZCREATIONDATE": unix_to_apple(NOON + 86_400 + 40),
                "ZACCOUNT1": 1,
                "ZFALLBACKPDFGENERATION": "GEN-1",
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 37,
                "Z_ENT": 5,
                "ZIDENTIFIER": "PDF-CLOUD-MISSING",
                "ZNOTE": 11,
                "ZTYPEUTI": "com.apple.paper.doc.pdf",
                "ZTITLE": "UndownloadedScan.pdf",
                "ZCREATIONDATE": unix_to_apple(NOON + 86_400 + 45),
                "ZACCOUNT1": 1,
                "ZFALLBACKPDFGENERATION": "GEN-1",
                "ZMARKEDFORDELETION": 0,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 38,
                "Z_ENT": 5,
                "ZIDENTIFIER": "ATT-DELETED-SOFT",
                "ZNOTE": 12,
                "ZTYPEUTI": "public.png",
                "ZTITLE": "DeletedAttachment.png",
                "ZCREATIONDATE": unix_to_apple(NOON + 10_100),
                "ZACCOUNT1": 1,
                "ZMARKEDFORDELETION": 1,
            },
        )
        _insert_obj(
            conn,
            {
                "Z_PK": 40,
                "Z_ENT": 9,
                "ZIDENTIFIER": "TAG-PROJECT",
                "ZTYPEUTI1": "com.apple.notes.inlinetextattachment.hashtag",
                "ZALTTEXT": "#project",
                "ZNOTE1": 10,
            },
        )
        conn.commit()
    finally:
        conn.close()

    # Write ONLY downloaded attachment files on disk (intentionally omit IMG-CLOUD-MISSING and PDF-CLOUD-MISSING)
    acct_dir = root_dir / "Accounts" / "ACCOUNT-SYNTH-1"
    for gen, payload in (("GEN-1", b"\xff\xd8\xff\xe0OLDGEN\xff\xd9"), ("GEN-2", b"\xff\xd8\xff\xe0CURGEN\xff\xd9")):
        p = acct_dir / "Media" / "MEDIA-DOWNLOADED" / gen
        p.mkdir(parents=True, exist_ok=True)
        (p / "diagram.jpeg").write_bytes(payload)

    draw_dir = acct_dir / "FallbackImages" / "DRAW-RENDERED" / "GEN-1"
    draw_dir.mkdir(parents=True, exist_ok=True)
    (draw_dir / "FallbackImage.png").write_bytes(b"\x89PNG\r\n\x1a\nSYNTHDRAW")

    pdf_dir = acct_dir / "FallbackPDFs" / "PDF-MARKUP" / "GEN-1"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    (pdf_dir / "FallbackPDF.pdf").write_bytes(b"%PDF-1.4\n%synthetic-annotated\n")

    return {"note_store_path": str(db_path), "raw": read_raw_apple_notes(db_path)}


def build_decoy_contacts_home(fake_home: Path) -> Path:
    """Create a synthetic isolated HOME with a decoy AddressBook-v22.abcddb matching sam.personal@example.test."""
    ab_dir = fake_home / "Library" / "Application Support" / "AddressBook"
    ab_dir.mkdir(parents=True, exist_ok=True)
    db_path = ab_dir / "AddressBook-v22.abcddb"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE ZABCDRECORD (
                Z_PK INTEGER PRIMARY KEY,
                ZFIRSTNAME VARCHAR,
                ZLASTNAME VARCHAR,
                ZORGANIZATION VARCHAR,
                ZEXTERNALUUID VARCHAR
            );
            CREATE TABLE ZABCDEMAILADDRESS (
                Z_PK INTEGER PRIMARY KEY,
                ZOWNER INTEGER,
                ZADDRESS VARCHAR
            );
            CREATE TABLE ZABCDPHONENUMBER (
                Z_PK INTEGER PRIMARY KEY,
                ZOWNER INTEGER,
                ZFULLNUMBER VARCHAR
            );
            """
        )
        conn.execute(
            "INSERT INTO ZABCDRECORD VALUES (1, 'Sam', 'DecoyCard', NULL, ?)",
            (DECOY_CONTACT_ID,),
        )
        conn.execute("INSERT INTO ZABCDEMAILADDRESS VALUES (1, 1, 'sam.personal@example.test')")
        conn.execute("INSERT INTO ZABCDPHONENUMBER VALUES (1, 1, ?)", (DECOY_CONTACT_PHONE,))
        conn.commit()
    finally:
        conn.close()
    return db_path


def build_wal_probe_fixture(wal_dir: Path) -> Path:
    """Create initial NoteStore.sqlite for WAL & exclusive-lock testing."""
    wal_dir.mkdir(parents=True, exist_ok=True)
    db_path = wal_dir / "NoteStore.sqlite"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    try:
        _init_notes_schema(conn)
        _insert_obj(conn, {"Z_PK": 1, "Z_ENT": 14, "ZIDENTIFIER": "ACCOUNT-WAL", "ZUSERRECORDNAME": USER_YOU})
        _insert_obj(conn, {"Z_PK": 2, "Z_ENT": 15, "ZIDENTIFIER": "FOLDER-WAL", "ZTITLE2": "Notes", "ZFOLDERTYPE": 0})
        _insert_obj(
            conn,
            {
                "Z_PK": 101,
                "Z_ENT": 12,
                "ZIDENTIFIER": "NOTE-WAL-CHECKPOINTED",
                "ZMARKEDFORDELETION": 0,
                "ZTITLE1": "Checkpointed Note",
                "ZCREATIONDATE3": unix_to_apple(NOON),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 10),
                "ZISPASSWORDPROTECTED": 0,
                "ZISPINNED": 0,
                "ZFOLDER": 2,
                "ZACCOUNT7": 1,
            },
        )
        conn.execute(
            "INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (101, ?)",
            (encode_note_zdata([REPLICA_YOU_MAC], [{"text": "Checkpointed Note\nBody", "replica": 1, "at": NOON + 10}]),),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def build_schema_drift_fixtures(fixture_root: Path) -> None:
    """Build 3 schema/metadata drift databases testing macOS version & parse edge cases."""
    # 1. Older macOS Core Data suffix drift (ZCREATIONDATE1 / ZACCOUNT4 instead of ZCREATIONDATE3 / ZACCOUNT7)
    d1 = fixture_root / "schema_legacy_suffix"
    d1.mkdir(parents=True, exist_ok=True)
    c1 = sqlite3.connect(d1 / "NoteStore.sqlite")
    try:
        c1.executescript(
            """
            CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR);
            INSERT INTO Z_PRIMARYKEY VALUES (12, 'ICNote');
            CREATE TABLE ZICCLOUDSYNCINGOBJECT (
                Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZIDENTIFIER VARCHAR,
                ZMARKEDFORDELETION INTEGER, ZTITLE1 VARCHAR, ZCREATIONDATE1 TIMESTAMP,
                ZMODIFICATIONDATE1 TIMESTAMP, ZACCOUNT4 INTEGER
            );
            CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, ZNOTE INTEGER, ZDATA BLOB);
            INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES (1, 12, 'NOTE-OLD-MACOS', 0, 'Old macOS', 700000000, 700000100, 1);
            """
        )
        c1.commit()
    finally:
        c1.close()

    # 2. Missing ICNote entity in Z_PRIMARYKEY
    d2 = fixture_root / "schema_missing_entity"
    d2.mkdir(parents=True, exist_ok=True)
    c2 = sqlite3.connect(d2 / "NoteStore.sqlite")
    try:
        c2.executescript(
            """
            CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR);
            INSERT INTO Z_PRIMARYKEY VALUES (14, 'ICAccount');
            CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER);
            """
        )
        c2.commit()
    finally:
        c2.close()

    # 3. Corrupt ZREPLICAIDTOUSERIDDICTDATA + corrupt ZSERVERSHAREDATA + out-of-range writtenAt (2**60)
    d3 = fixture_root / "schema_corrupt_meta"
    d3.mkdir(parents=True, exist_ok=True)
    c3 = sqlite3.connect(d3 / "NoteStore.sqlite")
    try:
        _init_notes_schema(c3)
        _insert_obj(c3, {"Z_PK": 1, "Z_ENT": 14, "ZIDENTIFIER": "ACCOUNT-1", "ZUSERRECORDNAME": USER_YOU})
        _insert_obj(c3, {"Z_PK": 2, "Z_ENT": 15, "ZIDENTIFIER": "FOLDER-1", "ZTITLE2": "Notes", "ZFOLDERTYPE": 0})
        _insert_obj(
            c3,
            {
                "Z_PK": 10,
                "Z_ENT": 12,
                "ZIDENTIFIER": "NOTE-CORRUPT-META",
                "ZMARKEDFORDELETION": 0,
                "ZTITLE1": "Corrupt Metadata Note",
                "ZCREATIONDATE3": unix_to_apple(NOON),
                "ZMODIFICATIONDATE1": unix_to_apple(NOON + 50),
                "ZISPASSWORDPROTECTED": 0,
                "ZFOLDER": 2,
                "ZACCOUNT7": 1,
                "ZREPLICAIDTOUSERIDDICTDATA": b"\x08\x80",  # truncated varint
                "ZSERVERSHAREDATA": b"not-a-bplist",
            },
        )
        c3.execute(
            "INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (10, ?)",
            (
                encode_note_zdata(
                    [REPLICA_YOU_MAC],
                    [
                        {"text": "Corrupt Metadata Note\n", "replica": 1, "style": 0, "at": 2**60},
                        {"text": "Readable body despite corrupt metadata", "replica": 1},
                    ],
                ),
            ),
        )
        c3.commit()
    finally:
        c3.close()


def build_boundary_notes_fixture(boundary_dir: Path) -> dict[str, Any]:
    """Build 5-note boundary fixture testing half-open [since, until), sub-second float, and CRDT writtenAt > modified."""
    boundary_dir.mkdir(parents=True, exist_ok=True)
    db_path = boundary_dir / "NoteStore.sqlite"
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        _init_notes_schema(conn)
        _insert_obj(conn, {"Z_PK": 1, "Z_ENT": 14, "ZIDENTIFIER": "ACCT-B", "ZUSERRECORDNAME": USER_YOU})
        _insert_obj(conn, {"Z_PK": 2, "Z_ENT": 15, "ZIDENTIFIER": "FOLD-B", "ZTITLE2": "Notes", "ZFOLDERTYPE": 0})

        rows = [
            # B1: exact since (100.0) -> INCLUDED (half-open [since, until))
            (1, "B1-EXACT-SINCE", BOUNDARY_SINCE_UNIX, BOUNDARY_SINCE_UNIX, BOUNDARY_SINCE_UNIX),
            # B2: since + 0.5s fractional Apple timestamp -> INCLUDED with .500Z preserved
            (2, "B2-SINCE-HALF-SEC", BOUNDARY_SINCE_UNIX, BOUNDARY_SINCE_UNIX + 0.5, BOUNDARY_SINCE_UNIX),
            # B3: ZMODIFICATIONDATE1 BEFORE since (since - 50), BUT CRDT writtenAt INSIDE window (since + 40) -> INCLUDED
            (3, "B3-CRDT-LATER-THAN-MODIFIED", BOUNDARY_SINCE_UNIX - 60, BOUNDARY_SINCE_UNIX - 50, BOUNDARY_SINCE_UNIX + 40),
            # B4: until - 1s -> INCLUDED
            (4, "B4-BEFORE-UNTIL", BOUNDARY_SINCE_UNIX, BOUNDARY_UNTIL_UNIX - 1, BOUNDARY_UNTIL_UNIX - 1),
            # B5: exact until (200.0) -> EXCLUDED (half-open [since, until))
            (5, "B5-EXACT-UNTIL", BOUNDARY_SINCE_UNIX, BOUNDARY_UNTIL_UNIX, BOUNDARY_UNTIL_UNIX),
        ]
        for pk, nid, created_u, mod_u, text_at in rows:
            _insert_obj(
                conn,
                {
                    "Z_PK": pk + 10,
                    "Z_ENT": 12,
                    "ZIDENTIFIER": nid,
                    "ZMARKEDFORDELETION": 0,
                    "ZTITLE1": nid,
                    "ZCREATIONDATE3": unix_to_apple(created_u),
                    "ZMODIFICATIONDATE1": unix_to_apple(mod_u),
                    "ZISPASSWORDPROTECTED": 0,
                    "ZFOLDER": 2,
                    "ZACCOUNT7": 1,
                },
            )
            conn.execute(
                "INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (?, ?)",
                (
                    pk + 10,
                    encode_note_zdata(
                        [REPLICA_YOU_MAC],
                        [{"text": f"{nid}\nbody", "replica": 1, "at": text_at}],
                    ),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return {"note_store_path": str(db_path), "raw": read_raw_apple_notes(db_path)}


def build_scale_notes_fixture(scale_dir: Path, *, count: int = 2000) -> dict[str, Any]:
    """Build a synthetic 2,000-note NoteStore.sqlite spanning 365 days for full vs incremental scan cost."""
    scale_dir.mkdir(parents=True, exist_ok=True)
    db_path = scale_dir / "NoteStore.sqlite"
    if db_path.exists():
        db_path.unlink()

    span_seconds = 365 * 86_400
    start_unix = NOON - span_seconds
    step_s = span_seconds // count

    conn = sqlite3.connect(db_path)
    try:
        _init_notes_schema(conn)
        _insert_obj(conn, {"Z_PK": 1, "Z_ENT": 14, "ZIDENTIFIER": "ACCT-SCALE", "ZUSERRECORDNAME": USER_YOU})
        _insert_obj(conn, {"Z_PK": 2, "Z_ENT": 15, "ZIDENTIFIER": "FOLD-SCALE", "ZTITLE2": "Notes", "ZFOLDERTYPE": 0})

        note_rows = []
        data_rows = []
        for i in range(1, count + 1):
            pk = 100 + i
            t_u = start_unix + i * step_s
            note_rows.append(
                (
                    pk,
                    12,
                    f"NOTE-SCALE-{i:04d}",
                    0,
                    f"Synthetic Note {i}",
                    unix_to_apple(t_u - 60),
                    unix_to_apple(t_u),
                    0,
                    0,
                    2,
                    1,
                )
            )
            zdata = encode_note_zdata(
                [REPLICA_YOU_MAC],
                [
                    {"text": f"Synthetic Note {i}\n", "replica": 1, "style": 0, "at": t_u - 30},
                    {
                        "text": f"Paragraph body for note {i} with searchable content and bullet items.\n",
                        "replica": 1,
                        "at": t_u,
                    },
                ],
            )
            data_rows.append((pk, zdata))

        conn.executemany(
            """
            INSERT INTO ZICCLOUDSYNCINGOBJECT (
                Z_PK, Z_ENT, ZIDENTIFIER, ZMARKEDFORDELETION, ZTITLE1,
                ZCREATIONDATE3, ZMODIFICATIONDATE1, ZISPASSWORDPROTECTED,
                ZISPINNED, ZFOLDER, ZACCOUNT7
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            note_rows,
        )
        conn.executemany("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (?, ?)", data_rows)
        conn.commit()
    finally:
        conn.close()

    return {
        "note_store_path": str(db_path),
        "db_bytes": db_path.stat().st_size,
        "count": count,
        "span_days": 365,
        "last_day_since_iso": "2025-03-31T12:00:00.000Z",
    }


def _sanitize_paths(obj: Any, replacements: list[tuple[str, str]]) -> Any:
    """Replace temporary host paths with deterministic synthetic markers before committing JSON."""
    if isinstance(obj, str):
        out = obj
        for raw_prefix, marker in replacements:
            out = out.replace(raw_prefix, marker)
        return out
    if isinstance(obj, list):
        return [_sanitize_paths(x, replacements) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_paths(v, replacements) for k, v in obj.items()}
    return obj


def _normalize_transformer_asserted_at(actions_by_id: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """Strip wall-clock @assertedAt on Transformer outputs so deterministic comparisons remain stable."""
    def clean(node: Any) -> Any:
        if isinstance(node, list):
            return [clean(x) for x in node]
        if isinstance(node, dict):
            return {k: clean(v) for k, v in node.items() if k != "@assertedAt"}
        return node

    return {k: clean(v) for k, v in actions_by_id.items()}


def run_apple_notes_fidelity_evaluation(
    chronicle_dir: Path,
    *,
    allow_unpinned: bool = False,
    include_scale_benchmark: bool = True,
) -> dict[str, Any]:
    """Build all #40 synthetic isolated Apple Notes fixtures, run pinned Chronicle 6caefe2, and reconcile."""
    with tempfile.TemporaryDirectory(prefix="lh-chronicle-40-") as tmp:
        root = Path(tmp)
        primary_fx = build_primary_notes_fixture(root / "primary")
        build_decoy_contacts_home(root / "fake_home")
        build_wal_probe_fixture(root / "wal_probe")
        build_schema_drift_fixtures(root)
        boundary_fx = build_boundary_notes_fixture(root / "boundary")

        extra = [
            "--fixture-root",
            str(root),
            "--boundary-since",
            BOUNDARY_SINCE_ISO,
            "--boundary-until",
            BOUNDARY_UNTIL_ISO,
        ]
        scale_meta: dict[str, Any] | None = None
        if include_scale_benchmark:
            scale_fx = build_scale_notes_fixture(root / "scale_2k", count=2000)
            extra.extend(["--scale-since", scale_fx["last_day_since_iso"]])
            scale_meta = {
                "note_count": scale_fx["count"],
                "span_days": scale_fx["span_days"],
                "db_bytes": scale_fx["db_bytes"],
                "incremental_since_iso": scale_fx["last_day_since_iso"],
            }

        live = run_live_chronicle(
            chronicle_dir,
            "apple-notes-fidelity",
            root / "work",
            allow_unpinned=allow_unpinned,
            extra_args=extra,
        )

        # Resolve symlinks on macOS (/var -> /private/var) for complete path sanitization
        path_replacements = sorted(
            {
                (str((root / "primary").resolve()), "<fixture_primary>"),
                (str(root / "primary"), "<fixture_primary>"),
                (str(root.resolve()), "<fixture_root>"),
                (str(root), "<fixture_root>"),
            },
            key=lambda kv: -len(kv[0]),
        )
        live = _sanitize_paths(live, path_replacements)

    # 1. Three-layer reconciliation of the 15-note primary fixture via #38 shared compare_three_layers
    notes_ext_clean = strip_volatile_extraction_fields(live["primary"]["notes"]["extracted"])
    notes_trans_clean = _normalize_transformer_asserted_at(live["primary"]["notes"]["transformed_by_id"])
    primary_cmp = compare_three_layers(
        primary_fx["raw"]["notes"],
        notes_ext_clean,
        notes_trans_clean,
        transformed_occurrences=_normalize_transformer_asserted_at(live["primary"]["notes"])["transformed_occurrences"],
        raw_id_key="id",
        extracted_id_key="id",
        skip_classifier=classify_apple_notes_skip_reason,
        primary_action_type="UpdateAction",
        flag_agent_as_inferred=False,
        extra_loss_analyzer=analyze_apple_notes_row_losses,
    )

    # 2. Explicit distinction summaries built directly from independent raw reference vs live outputs
    ext_by_id = {r["data"]["id"]: r["data"] for r in notes_ext_clean}
    raw_by_id = {n["id"]: n for n in primary_fx["raw"]["notes"]}
    cmp_row_by_id = {r["id"]: r for r in primary_cmp["per_row"]}

    # 2a. Explicit-empty vs locked vs missing vs corrupt vs zero-len vs empty-gzip vs missing-document table
    empty_vs_failure: dict[str, Any] = {}
    for nid in (
        "NOTE-EMPTY-VALID",
        "NOTE-LOCKED",
        "NOTE-MISSING-DATA",
        "NOTE-CORRUPT-ZDATA",
        "NOTE-ZERO-LEN-ZDATA",
        "NOTE-EMPTY-GZIP-ZDATA",
        "NOTE-UNREADABLE-NO-DOC",
    ):
        raw_n = raw_by_id[nid]
        ext_n = ext_by_id[nid]
        upd = next(a for a in notes_trans_clean[nid] if a["@type"] == "UpdateAction")
        work = upd["object"]
        empty_vs_failure[nid] = {
            "raw_body_state": raw_n["raw_body_analysis"]["body_state"],
            "raw_locked": raw_n["locked"],
            "raw_zdata_bytes": raw_n["raw_zdata_bytes"],
            "raw_decode_error": raw_n["raw_body_analysis"]["decode_error"],
            "extractor_locked": ext_n["locked"],
            "extractor_body": ext_n["body"],
            "extractor_has_error_field": "error" in ext_n,
            "transformer_has_body": "body" in work,
            "transformer_has_locked_flag": "locked" in work,
            "transformer_asserts": work.get("@asserts"),
            "reconciled_losses": cmp_row_by_id[nid]["losses"],
        }

    # 2b. Current body vs surviving edits vs unrecoverable CRDT tombstones
    edits_ext_clean = strip_volatile_extraction_fields(live["primary"]["edits"]["extracted"])
    edits_trans_clean = _normalize_transformer_asserted_at(live["primary"]["edits"]["transformed_by_id"])
    edits_by_note: dict[str, list[dict[str, Any]]] = {}
    all_edit_labeled: list[tuple[str, dict[str, Any]]] = []
    for idx, er in enumerate(edits_ext_clean):
        ed = er["data"]
        nid = ed["note"]["id"]
        eid = f"{nid}#{idx}"
        acts = edits_trans_clean.get(eid, [])
        upd = acts[0] if acts else None
        if upd is not None:
            all_edit_labeled.append((eid, upd))
        edits_by_note.setdefault(nid, []).append(
            {
                "author_id": (ed.get("author") or {}).get("id"),
                "author_self": (ed.get("author") or {}).get("self"),
                "start": ed["start"],
                "end": ed["end"],
                "text": ed["text"],
                "characters": ed["characters"],
                "replicas": ed["replicas"],
                "transformer_key": resolve_action_key(upd)[1] if upd else None,
                "transformer_agent_source_id": (upd.get("agent") or {}).get("sourceId") if upd else None,
                "transformer_preserves_replicas": ("replicas" in upd) if upd else False,
            }
        )

    body_vs_history_and_deleted = {
        "NOTE-SHARED-EDITS": {
            "raw_live_chars": raw_by_id["NOTE-SHARED-EDITS"]["raw_body_analysis"]["live_chars"],
            "raw_tombstone_count": raw_by_id["NOTE-SHARED-EDITS"]["raw_body_analysis"]["tombstone_count"],
            "raw_tombstone_deleted_chars": raw_by_id["NOTE-SHARED-EDITS"]["raw_body_analysis"]["tombstone_deleted_chars"],
            "deleted_text_recoverable_from_raw_db": False,
            "extractor_current_body": ext_by_id["NOTE-SHARED-EDITS"]["body"],
            "surviving_edits": edits_by_note.get("NOTE-SHARED-EDITS", []),
        },
        "NOTE-ALL-DELETED-SESSION": {
            "raw_tombstone_count": raw_by_id["NOTE-ALL-DELETED-SESSION"]["raw_body_analysis"]["tombstone_count"],
            "raw_tombstone_deleted_chars": raw_by_id["NOTE-ALL-DELETED-SESSION"]["raw_body_analysis"]["tombstone_deleted_chars"],
            "deleted_session_recovered": False,
            "extractor_current_body": ext_by_id["NOTE-ALL-DELETED-SESSION"]["body"],
            "surviving_edits": edits_by_note.get("NOTE-ALL-DELETED-SESSION", []),
        },
        "NOTE-PRE2021-UNDATED": {
            "raw_timed_runs": raw_by_id["NOTE-PRE2021-UNDATED"]["raw_body_analysis"]["timed_run_count"],
            "raw_undated_runs": raw_by_id["NOTE-PRE2021-UNDATED"]["raw_body_analysis"]["undated_run_count"],
            "extractor_current_body": ext_by_id["NOTE-PRE2021-UNDATED"]["body"],
            "surviving_edits": edits_by_note.get("NOTE-PRE2021-UNDATED", []),
        },
        "NOTE-UNMAPPED-COLLISION": {
            "raw_replica_count": raw_by_id["NOTE-UNMAPPED-COLLISION"]["raw_body_analysis"]["replica_count"],
            "surviving_edits": edits_by_note.get("NOTE-UNMAPPED-COLLISION", []),
        },
        "NOTE-TRASH-FOLDER": {
            "raw_folder_trash": raw_by_id["NOTE-TRASH-FOLDER"]["folder_trash"],
            "extractor_folder": ext_by_id["NOTE-TRASH-FOLDER"]["folder"],
            "transformer_folder": next(
                a for a in notes_trans_clean["NOTE-TRASH-FOLDER"] if a["@type"] == "UpdateAction"
            )["object"].get("isPartOf"),
        },
        "total_edits_default_20m_gap": len(edits_ext_clean),
        "total_edits_fine_30s_gap": live["primary_fine_session_gap_edits_count"],
        "edit_key_collisions": find_action_key_collisions(all_edit_labeled),
    }

    # 2c. Attachments: path vs bytes vs undownloaded cloud placeholder vs dropped non-file/deleted
    att_reconciliation: list[dict[str, Any]] = []
    all_ext_atts: dict[str, dict[str, Any]] = {}
    all_trans_media: dict[str, dict[str, Any]] = {}
    for nid, ext_n in ext_by_id.items():
        for a in ext_n.get("attachments", []):
            all_ext_atts[a["id"]] = a
        upd = next((a for a in notes_trans_clean.get(nid, []) if a["@type"] == "UpdateAction"), None)
        for m in ((upd or {}).get("object") or {}).get("contains", []):
            if isinstance(m, dict) and "sourceId" in m:
                all_trans_media[m["sourceId"]] = m

    for raw_att in primary_fx["raw"]["attachments"]:
        aid = raw_att["id"]
        ext_att = all_ext_atts.get(aid)
        trans_m = all_trans_media.get(aid)
        att_reconciliation.append(
            {
                "id": aid,
                "uti": raw_att["uti"],
                "raw_marked_for_deletion": raw_att["marked_for_deletion"],
                "raw_expected_relative_path": raw_att["expected_relative_path"],
                "raw_file_exists_on_disk": raw_att["file_exists_on_disk"],
                "raw_byte_size": raw_att["byte_size"],
                "raw_sha256": raw_att["sha256"],
                "raw_undownloaded_cloud_placeholder": raw_att["is_undownloaded_cloud_placeholder"],
                "extractor_present": ext_att is not None,
                "extractor_file_path": ext_att.get("file") if ext_att else None,
                "extractor_includes_bytes_or_hash": False,
                "transformer_present_in_contains": trans_m is not None,
                "transformer_type": trans_m.get("@type") if trans_m else None,
                "transformer_content_path": trans_m.get("contentPath") if trans_m else None,
            }
        )

    # 2d. Author hints vs verified identity & explicit unknowns
    partner_ext = ext_by_id["NOTE-PARTNER-SHARED"]
    shared_ext = ext_by_id["NOTE-SHARED-EDITS"]
    pre2021_ext = ext_by_id["NOTE-PRE2021-UNDATED"]
    author_attribution = {
        "shared_note_creator_hint": shared_ext["creator"],
        "partner_note_creator_hint_cross_share_pooled": partner_ext["creator"],
        "partner_note_last_edit_unmapped_replica": partner_ext["lastEdit"],
        "unaccepted_invitee_email_dropped": (
            "pending.invite@example.test" not in json.dumps(notes_ext_clean)
        ),
        "unsynced_local_note_inferred_self": {
            "raw_has_server_record": raw_by_id["NOTE-PRE2021-UNDATED"]["has_server_record"],
            "raw_has_replica_map": raw_by_id["NOTE-PRE2021-UNDATED"]["has_replica_map"],
            "extractor_creator": pre2021_ext["creator"],
            "extractor_last_edit_author": pre2021_ext["lastEdit"]["author"],
        },
        "two_unmapped_replicas_collapsed_in_edits": edits_by_note.get("NOTE-UNMAPPED-COLLISION", []),
    }

    # 3. Summarize Contacts offline negative control
    cc = live["contacts_negative_control"]
    def_unauth_json = json.dumps(cc["transformer_default_unauthorized_on_decoy_home"])
    no_auth_json = json.dumps(cc["transformer_no_contact_auth_negative_control"])
    ext_only_json = json.dumps(cc["extractor_only_with_decoy_home"])
    contacts_summary = {
        "extractor_only_homedir_isolated": cc["extractor_only_with_decoy_home"]["homedir_isolated"],
        "extractor_only_leaked_decoy_contact": (
            DECOY_CONTACT_ID in ext_only_json or DECOY_CONTACT_PHONE_E164 in ext_only_json
        ),
        "transformer_default_homedir_isolated": cc["transformer_default_unauthorized_on_decoy_home"]["homedir_isolated"],
        "transformer_default_silently_read_decoy_contacts": (
            DECOY_CONTACT_ID in def_unauth_json
            and DECOY_CONTACT_PHONE_E164 in def_unauth_json
            and len(cc["transformer_default_unauthorized_on_decoy_home"]["apple_contacts_nodes"]) > 0
        ),
        "transformer_default_apple_contacts_nodes": cc["transformer_default_unauthorized_on_decoy_home"][
            "apple_contacts_nodes"
        ],
        "no_auth_control_homedir_isolated": cc["transformer_no_contact_auth_negative_control"]["homedir_isolated"],
        "no_auth_control_leaked_decoy_contact": (
            DECOY_CONTACT_ID in no_auth_json
            or DECOY_CONTACT_PHONE_E164 in no_auth_json
            or len(cc["transformer_no_contact_auth_negative_control"]["apple_contacts_nodes"]) > 0
        ),
        "no_auth_control_attempted_lookup_handles": sorted(
            set(cc["transformer_no_contact_auth_negative_control"]["attempted_handles"])
        ),
        "no_auth_control_partner_creator_agent": cc["transformer_no_contact_auth_negative_control"][
            "partner_creator_agent"
        ],
    }

    return {
        "upstream": {
            "repo": UPSTREAM_REPO,
            "pinned_commit": live["upstream_commit"],
            "license": PINNED_LICENSE,
            "min_node_version": MIN_NODE_VERSION,
            "verified_node_version": live["node_version"],
            "harness_baseline_commit": HARNESS_BASELINE_COMMIT,
        },
        "scope": {
            "evaluated_source": "apple-notes",
            "evaluated_plugin": "@chronicle.app/apple-notes",
            "synthetic_fixtures_only": True,
            "unverified_real_device_scope": [
                "macOS TCC / Full Disk Access prompt behavior on real ~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite",
                "Real iCloud CloudKit sync races and live Notes.app WAL checkpoint contention",
                "Real macOS Contacts TCC authorization prompts",
                "Real locked-note password decryption (Apple CryptoKit / PBKDF2 / AES-GCM)",
                "Real older macOS NoteStore.sqlite databases across historical OS releases",
            ],
        },
        "primary_15_note_comparison": {
            "independent_raw_note_ids": [n["id"] for n in primary_fx["raw"]["notes"]],
            "static_databases_declared": live["primary"]["static_databases_declared"],
            "survey": live["primary"]["survey"],
            "comparison": primary_cmp,
        },
        "empty_vs_failure_distinction": empty_vs_failure,
        "body_vs_history_and_deleted_fragments": body_vs_history_and_deleted,
        "attachments_path_vs_bytes_and_cloud": att_reconciliation,
        "sharing_and_author_attribution": author_attribution,
        "contacts_offline_negative_control": contacts_summary,
        "wal_and_snapshot_probe": live["wal_and_lock_probe"],
        "schema_drift_probe": live["schema_drift_probe"],
        "boundary_and_survey": {
            "raw_note_ids": [n["id"] for n in boundary_fx["raw"]["notes"]],
            **live["boundary_and_survey"],
        },
        "scale_and_scan_cost": {
            "fixture": scale_meta,
            "measurements": live["scale_benchmark"],
        },
    }


def evaluate_single_notes_db(
    chronicle_dir: Path,
    note_store_path: Path,
    *,
    allow_unpinned: bool = False,
) -> dict[str, Any]:
    """Run all three layers (independent raw DB -> Extractor -> Transformer) on one synthetic NoteStore.sqlite."""
    raw = read_raw_apple_notes(note_store_path)
    with tempfile.TemporaryDirectory(prefix="lh-chronicle-40-single-") as tmp:
        live = run_live_chronicle(
            chronicle_dir,
            "apple-notes-db",
            Path(tmp),
            allow_unpinned=allow_unpinned,
            extra_args=["--note-store-path", str(note_store_path)],
        )
    notes_ext_clean = strip_volatile_extraction_fields(live["notes"]["extracted"])
    notes_trans_clean = _normalize_transformer_asserted_at(live["notes"]["transformed_by_id"])
    comparison = compare_three_layers(
        raw["notes"],
        notes_ext_clean,
        notes_trans_clean,
        transformed_occurrences=_normalize_transformer_asserted_at(live["notes"])["transformed_occurrences"],
        raw_id_key="id",
        extracted_id_key="id",
        skip_classifier=classify_apple_notes_skip_reason,
        primary_action_type="UpdateAction",
        flag_agent_as_inferred=False,
        extra_loss_analyzer=analyze_apple_notes_row_losses,
    )
    return {
        "upstream_commit": live["upstream_commit"],
        "raw": raw,
        "extracted_by_id": {r["data"]["id"]: r["data"] for r in notes_ext_clean},
        "transformed_by_id": notes_trans_clean,
        "comparison": comparison,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run #40 Apple Notes fidelity evaluation against pinned Chronicle 6caefe2")
    ap.add_argument("--chronicle-dir", required=True, type=Path, help="Path to built Chronicle 6caefe2 checkout")
    ap.add_argument("--write", type=Path, help="Optional output path for sanitized JSON evidence")
    ap.add_argument("--allow-unpinned", action="store_true", help="Allow commit other than pinned 6caefe2")
    ap.add_argument("--no-scale", action="store_true", help="Skip 2,000-note scale benchmark")
    args = ap.parse_args(argv)

    result = run_apple_notes_fidelity_evaluation(
        args.chronicle_dir,
        allow_unpinned=args.allow_unpinned,
        include_scale_benchmark=not args.no_scale,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.write:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
