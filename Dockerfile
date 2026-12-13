FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AUDITSTACK_HOST=0.0.0.0 \
    AUDITSTACK_PORT=8080

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py streamlit_app.py wellknown.json LICENSE ./
COPY .streamlit ./.streamlit
COPY samples ./samples
COPY src ./src

# Pre-seed synthetic SQLite ledger database
RUN python -m src.data.init_db

EXPOSE 8080

CMD ["python", "app.py", "--host", "0.0.0.0", "--port", "8080"]
