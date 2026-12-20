FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "autobahn[asyncio,serialization]==24.4.2" aiohttp==3.10.11 cbor2==5.6.5
COPY broker_agent.py ./
EXPOSE 9102
CMD ["python", "broker_agent.py"]
