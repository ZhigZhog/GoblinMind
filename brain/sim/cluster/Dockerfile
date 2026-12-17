# Mesh-cluster sim image — every service is this one image, the
# compose services just pick a role. The repo binds in read-only at
# /repo so container runs test the working tree, not a baked copy.
FROM python:3.12-slim

RUN pip install --no-cache-dir lupa

WORKDIR /repo
ENV PYTHONIOENCODING=utf-8
ENTRYPOINT ["python"]
