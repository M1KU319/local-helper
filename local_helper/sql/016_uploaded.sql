-- 经秘书入口传完的文件（docs/秘书接口.md 第 3.7 节，secretary/uploads.py）：哪台设备、什么时候传完的。
-- 引用它的记录到了就删掉这一行（不再管它）。传完一天还没有记录引用、或者那台设备吊销了：入口把文件从文件库里删掉，连登记。
-- 别的来源（8090）传的文件不在这里，不会被这样删。
CREATE TABLE uploaded (
  sha256     text PRIMARY KEY,
  device_id  text NOT NULL REFERENCES devices (device_id),
  stored_at  timestamptz NOT NULL DEFAULT now()
);
