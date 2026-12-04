# yangyang-studio-cue-sheet-search

录音提示表重叠检索与校订。服务接收录音提示表片段相关操作，输出受录音重录版本约束的时间码命中。业务规则、数据对象及变化见 [业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 serve
python3 -m service --db state/audition.sqlite3 demo --scenario fixtures/audition-demo.json
```

使用 Python 3.11.2。CLI、HTTP 服务和测试仅依赖标准库。已有 pytest 的环境可直接执行 `pytest -q`。

## 容器

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
docker compose down
```

共用试听候选（两席共见来源择优、逐席确认录音版本、签收与撤权按入账先后、凭据回读遮罩）见[业务说明](DOMAIN.md)末节，演示场景为 `fixtures/audition-demo.json`。

Compose 默认绑定本机端口 19513，命名卷保留数据库。查看 [HTTP 接口](docs/API.md)、[运维说明](docs/OPERATIONS.md)与[业务演示](docs/SCENARIO.md)。
