# Raraiya — container image
#
# The point of this image is "docker run and it works": no Python version to
# pick, no package manager to fight, no Node for the base install. Everything the
# server needs is the Python standard library.
#
#   docker build -t raraiya .
#   docker run --rm -p 8099:8099 -v ~/my-project:/work raraiya
#
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MI_WORKSPACE=/work

WORKDIR /app

# Only the package and its metadata: the web UI ships inside the package.
COPY pyproject.toml README.md LICENSE ./
COPY mi ./mi

RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 1000 raraiya

USER raraiya
WORKDIR /work

EXPOSE 8099

# Read-only by default. Add --allow-write to permit editing files, submitting
# stages, and opening other folders.
ENTRYPOINT ["mi", "serve", "--host", "0.0.0.0", "--port", "8099"]
