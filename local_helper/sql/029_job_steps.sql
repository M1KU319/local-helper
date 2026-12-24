-- 029：后台一步一步做的活做到哪了（secretary/steps.py）：筛口述备忘（memos.py，一块录音两步：摘提醒、找跟进）、读办的事（errands.py，一条记录一步）。
-- 做成的那一步，写出来的东西和这一行在同一个事务里写：断了以后接着做，做过的不做第二遍。没做成的记下试了几次、上次什么时候试的，
-- 过几分钟再试；试满了告诉他，不再试。整条做完时（memo_screens、errand_seen 有了它），这里的几行一起删。
-- result 是那一步的留底（有备忘里的原话），收尾时拼成一条 audit.memo；彻底删除（erase.py）删掉这一版时一起删。
CREATE TABLE job_steps (
  record_seq bigint NOT NULL,           -- 在处理的那一版（records.seq）
  step       text NOT NULL,
  done       boolean NOT NULL,
  tries      integer NOT NULL,          -- 没做成过几次
  tried_at   timestamptz NOT NULL DEFAULT now(),
  result     jsonb NOT NULL,
  PRIMARY KEY (record_seq, step)
);
