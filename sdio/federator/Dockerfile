FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask==3.0.3 pymysql==1.1.1 requests==2.32.3
COPY sdio_common.py federator.py ./
COPY functions ./functions
EXPOSE 7070
CMD ["python", "federator.py"]
