-- 秘书入口的分块上传（docs/秘书接口.md 第 3.7 节，secretary/uploads.py）：一台设备传到一半的一个文件。
-- 一块一块接在临时文件后面（文件库的 tmp/upload-<设备>-<指纹>），received 是已经收下的字节数。
-- 传完、指纹对上就进文件库（blobs），这一行和临时文件删掉。7 天没有新的一块：入口把它们删掉。
-- 一台设备只能接着传自己传到一半的：主键里有设备。
CREATE TABLE uploads (
  device_id   text NOT NULL REFERENCES devices (device_id),
  sha256      text NOT NULL,
  size        bigint NOT NULL,
  mime        text,
  received    bigint NOT NULL DEFAULT 0,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (device_id, sha256)
);
