# AeroGraph backend: FastAPI + YOLO (ONNX, CPU) + optional CLIP visual search.
# Build from the repository root:  docker build -f docker/backend.Dockerfile .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# CPU torch first, from the PyTorch index: ultralytics would otherwise pull the
# much larger CUDA build from PyPI.
COPY backend/requirements-visual.txt backend/requirements.txt backend/
RUN pip install -r backend/requirements-visual.txt \
 && pip install -r backend/requirements.txt \
 && pip uninstall -y opencv-python opencv-python-headless \
 && pip install --no-deps opencv-python-headless==4.10.0.84
# ultralytics depends on opencv-python, which needs libGL and shares its files
# with the headless build: without the last two lines "import cv2" fails here.

COPY backend/ backend/

RUN useradd --create-home --uid 10001 aerograph \
 && mkdir -p data backend/models \
 && chown -R aerograph:aerograph /app
USER aerograph

# Sessions, ChromaDB and safety contacts live in data/; the exported YOLO
# model in backend/models/. Mount both so they survive a rebuild.
VOLUME ["/app/data", "/app/backend/models"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
