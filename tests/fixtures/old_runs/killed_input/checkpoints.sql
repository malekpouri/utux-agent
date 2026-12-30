BEGIN TRANSACTION;
CREATE TABLE checkpoints (
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                parent_checkpoint_id TEXT,
                type TEXT,
                checkpoint BLOB,
                metadata BLOB,
                PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
            );
INSERT INTO "checkpoints" VALUES('e-000005','','1f2040dd-09af-6a89-bfff-0dd994ab14d1',NULL,'msgpack',X'87A17604A27473D920323032362D31322D33305430343A35393A33382E3238313031332B30303A3030A26964D92431663230343064642D303961662D366138392D626666662D306464393934616231346431AE6368616E6E656C5F76616C75657381A95F5F73746172745F5F82A673746167657380A7726573756C747390B06368616E6E656C5F76657273696F6E7381A95F5F73746172745F5FD93330303030303030303030303030303030303030303030303030303030303030312E302E36373034393130313630323339343131AD76657273696F6E735F7365656E81A95F5F696E7075745F5F80B0757064617465645F6368616E6E656C7391A95F5F73746172745F5F',X'7B22736F75726365223A2022696E707574222C202273746570223A202D312C2022706172656E7473223A207B7D7D');
CREATE TABLE writes (
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                task_path TEXT NOT NULL DEFAULT '',
                idx INTEGER NOT NULL,
                channel TEXT NOT NULL,
                type TEXT,
                value BLOB,
                PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
            );
INSERT INTO "writes" VALUES('e-000005','','1f2040dd-09af-6a89-bfff-0dd994ab14d1','440b1b25-0f5d-3af7-0ca6-1521ec8401c1','~__pregel_pull, __start__',0,'stages','msgpack',X'80');
INSERT INTO "writes" VALUES('e-000005','','1f2040dd-09af-6a89-bfff-0dd994ab14d1','440b1b25-0f5d-3af7-0ca6-1521ec8401c1','~__pregel_pull, __start__',1,'results','msgpack',X'90');
INSERT INTO "writes" VALUES('e-000005','','1f2040dd-09af-6a89-bfff-0dd994ab14d1','440b1b25-0f5d-3af7-0ca6-1521ec8401c1','~__pregel_pull, __start__',2,'branch:to:methodology','null',X'');
COMMIT;
