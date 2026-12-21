ARG BASE_IMAGE
FROM ${BASE_IMAGE}

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: \
    --require-hashes -r requirements.txt && python -m pip check
COPY __init__.py config.py database.py healthcheck.py main.py dialog.py menu.py cards.py seerr.py transport.py availability.py jellyfin.py enroll.py orders.py ./cinema/
USER 65534:65534
CMD ["python", "-Bu", "-m", "cinema.main"]
