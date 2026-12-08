-- 004：屏幕帧 → MP4 段。由投影器 screen_video 从总账里的 screen.video 算出来，随时可以清空重算。
-- 新的屏幕帧（screen.frame）不带图，图在 Screenpipe 压好的 MP4 段（screen.video）里；这张表记每一帧在哪一段的第几帧。

CREATE TABLE screen_frame_video (
  source_id    text   NOT NULL,
  frame_ext_id text   NOT NULL,   -- 那一帧（screen.frame）的 ext_id
  video_ext_id text   NOT NULL,   -- 它所在的 MP4 段（screen.video）的 ext_id
  video_seq    bigint NOT NULL,   -- MP4 段在总账里的编号
  offset_index int    NOT NULL,   -- 在 MP4 里按解码顺序是第几帧，从 0 数
  sha256       text   NOT NULL,   -- MP4 文件的指纹（文件库里的位置）
  PRIMARY KEY (source_id, frame_ext_id)
);
CREATE INDEX screen_frame_video_video ON screen_frame_video (source_id, video_ext_id);
