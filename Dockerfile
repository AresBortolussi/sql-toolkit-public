FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/sqltoolkit
COPY . .
RUN python -m pip install --no-cache-dir . './platform[excel]'
RUN useradd --uid 10001 --create-home toolkit
USER 10001
WORKDIR /work
ENTRYPOINT ["sqltoolkit"]
CMD ["--help"]
