# 云镜像（构建上下文 = 仓库根目录）
#   docker build -t learning-support-mvp .
#   docker run -d -p 8010:8010 --name lsm learning-support-mvp
#
# 注意：src/Dockerfile 是「只拷 src」的简化版，云端不要用它——
# 知识库需要仓库根目录的 docs/，否则 build_index 找不到文档。

# 注：基础镜像建议锁 digest（python:3.12-slim@sha256:...）。
#     本机网络无法访问 Docker Hub 解析 digest，暂保留标签；见 docs/安全/综合项目安全报告.md
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY src/requirements.lock ./requirements.lock
RUN pip install --no-cache-dir -r requirements.lock

# 业务文档 + 代码；build_index.py 会从 ../docs 找文档
COPY docs/ /app/docs/
COPY src/ /app/src/

WORKDIR /app/src

# 云端无 GPU：默认关闭模型，走确定性规则（Agent 自动切 scripted 模式）
RUN sed -i 's/"enabled": true/"enabled": false/' config.json \
    && python scripts/build_index.py \
    && test -s data/runtime/index.json

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8010/health',timeout=3).status==200 else 1)"

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010"]
