-- 总账的版本规则（docs/protocol.md 第 3 节，ingest.py 的 History）。

-- 一版的内容指纹：来源说的全部——payload、gone、开始和结束时间、时区偏移、附件（指纹、角色、名字、类型；不分先后，一模一样的算一个）。
-- 收件和这个升级脚本用的是同一个函数。时间按库里存的微秒算，数字按 jsonb 存下的样子算。
CREATE FUNCTION record_content(payload jsonb, gone boolean, t_event timestamptz, t_event_end timestamptz, tz_offset_min int, blobs jsonb)
RETURNS text LANGUAGE sql STABLE AS $$
  SELECT encode(sha256(convert_to(jsonb_build_object(
    'payload', payload, 'gone', gone, 'tz_offset_min', tz_offset_min,
    't_event', (extract(epoch FROM t_event) * 1000000)::bigint, 't_event_end', (extract(epoch FROM t_event_end) * 1000000)::bigint,
    'blobs', (SELECT coalesce(jsonb_agg(b::jsonb ORDER BY b COLLATE "C"), '[]') FROM (SELECT DISTINCT e::text AS b FROM jsonb_array_elements(blobs) e) d)
  )::text, 'UTF8')), 'hex')
$$;

ALTER TABLE records DROP CONSTRAINT records_source_id_kind_ext_id_content_sha256_key;
UPDATE records r SET content_sha256 = record_content(r.payload, r.gone, r.t_event, r.t_event_end, r.tz_offset_min, coalesce(b.blobs, '[]'))
  FROM records s LEFT JOIN (
    SELECT record_seq, jsonb_agg(jsonb_build_object('sha256', sha256, 'role', role, 'name', name, 'mime', mime)) AS blobs
    FROM record_blobs GROUP BY record_seq) b ON b.record_seq = s.seq
  WHERE s.seq = r.seq AND r.erased_by IS NULL;
-- 搬运器、邮件采集器每一版带自己的采集时间，由那头的那一行算出来（帧、邮件的时间；带 JPEG 的那一版晚 70 分钟，collectors/screenpipe.py 的
-- JPEG_AFTER），从头再搬时还是它。以前它们不带，记的是收到的时刻（t_received 里还有）。已经在总账里的照同一个算法改过来：不然从头再搬时
-- 每一条都像更早的一版，全要再存一遍；新发的带 JPEG 的一版也可能排在旧的第一版前面。谁先谁后照旧（按编号）。删除命令写的那几版不动。
UPDATE records r SET t_captured = n.t FROM (
  SELECT seq, max(t_event + CASE WHEN kind = 'screen.frame' AND EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = seq AND b.role = 'original')
                                 THEN interval '70 minutes' ELSE interval '0' END) OVER (PARTITION BY source_id, kind, ext_id ORDER BY seq) AS t
  FROM records WHERE (source_id = 'mac:screen' OR kind = 'email') AND device_id <> 'dev_erase') n WHERE n.seq = r.seq;
ALTER TABLE records ADD CONSTRAINT records_version UNIQUE (source_id, kind, ext_id, t_captured, content_sha256);

-- 同一个文件换个名字再附一次，是两个附件
ALTER TABLE record_blobs DROP CONSTRAINT record_blobs_pkey;
ALTER TABLE record_blobs ADD CONSTRAINT record_blobs_same UNIQUE NULLS NOT DISTINCT (record_seq, sha256, role, name, mime);

-- 来源又说了一遍、内容没变的：不存新版，只记什么时候说的、和哪一版一样。晚到的旧一版插进中间时要靠它知道后来又变回来了。
CREATE TABLE record_seen (
  n            bigint PRIMARY KEY,                     -- 和 records.seq 同一个序列里取的号：谁先到
  seq          bigint NOT NULL REFERENCES records (seq),
  t_captured   timestamptz NOT NULL,
  t_received   timestamptz NOT NULL DEFAULT now(),
  device_id    text NOT NULL,
  batch_sha256 text NOT NULL                           -- 那一批的归档里有这一行
);
CREATE INDEX record_seen_seq ON record_seen (seq);

-- 第一次收下这批时的回答；同一批再来照样回它
ALTER TABLE batches ADD COLUMN receipt jsonb;
UPDATE batches SET receipt = jsonb_build_object('records', record_count, 'new', new_records, 'same', record_count - new_records, 'refused', 0);
ALTER TABLE batches ALTER COLUMN receipt SET NOT NULL;

-- 一帧可以列在几个 MP4 段里（同一批截图又压了一次）：每段记一行，读图时认编号最大的那段。
-- 哪段先投影、哪段后来删了，都不影响剩下的那段。
ALTER TABLE screen_frame_video DROP CONSTRAINT screen_frame_video_pkey, ADD PRIMARY KEY (source_id, frame_ext_id, video_ext_id);

-- 没有人用，也不认彻底删掉的版本
DROP VIEW heads;
