# 可信构建阶段可准备依赖；实际任务运行时网络关闭。
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
COPY container_entry.py /opt/repoharness/container_entry.py
USER 65534:65534
ENTRYPOINT ["python", "-I", "/opt/repoharness/container_entry.py"]
