# factory-board: the ticket board and factory loop. Standard library only, so no dependency layer.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin board && mkdir /data && chown 10001 /data
WORKDIR /app
COPY services/board/omnifleet_board/ /app/omnifleet_board/
COPY LICENSE NOTICE /licenses/omnifleet/
COPY third_party/omnigent/ /licenses/omnigent/
USER 10001
EXPOSE 8080
CMD ["python3", "-m", "omnifleet_board"]
