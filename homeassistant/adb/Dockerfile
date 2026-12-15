ARG BASE_IMAGE
FROM ${BASE_IMAGE}

COPY fetch.py /fetch.py
RUN python -IB /fetch.py && adb version \
    && groupadd -g 65532 adb \
    && useradd --no-log-init -u 65532 -g adb -M -d /home/adb -s /usr/sbin/nologin adb \
    && install -d -o adb -g adb -m 0700 /home/adb/.android

COPY probe.py gx1.py bridge.py /
RUN chmod 0444 /probe.py /gx1.py /bridge.py
USER 65532:65532
