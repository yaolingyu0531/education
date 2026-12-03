# CI 配置（GitHub Actions）

> 放到 `.github/workflows/ci.yml` 即可启用。
> 用 Contents API 写该路径需要令牌带 `workflow` 权限；当前令牌只有 `repo`，故先以文档形式入库。

```yaml
name: ci

on:
  push:
    branches: [main]
  pull_request:

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Install deps
        run: pip install -r src/requirements.txt

      - name: Build knowledge index
        working-directory: src
        run: python scripts/build_index.py

      - name: Start service
        working-directory: src
        run: |
          nohup python -m uvicorn app.main:app --host 127.0.0.1 --port 8010 > /tmp/app.log 2>&1 &
          for i in $(seq 1 30); do
            curl -sf http://127.0.0.1:8010/health && break || sleep 1
          done

      - name: Run harness (37 assertions)
        run: python src/tests/harness.py --base http://127.0.0.1:8010

      - name: Upload server log on failure
        if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: server-log
          path: /tmp/app.log
```r

