FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY orchestra ./orchestra
COPY demo ./demo
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "demo.service", "gateway", "--port", "8080"]
