-- 008：秘书网关自己的设备。网关写的每一轮记录都记在它名下；读历史、算代号对照表只认它写的
-- （有写权限的采集端也能往总账里写 mac:gateway 的记录，那些不当历史用）。这台设备没有令牌。
INSERT INTO devices (device_id, name, platform) VALUES ('dev_gateway', 'gateway', 'gateway') ON CONFLICT DO NOTHING;
