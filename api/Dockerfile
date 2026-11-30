# Образ API сервиса скоринга. Сборка из корня репозитория
# (docker compose -f deployment/docker-compose.yml build api):
# модели, исходники и SQL копируются в образ, версии библиотек берутся
# из requirements-api.txt (подмножество requirements.txt без инструментов
# обучения: torch, optuna, shap и другие тяжелые пакеты API не нужны).
# Версия python закреплена по models/model_metadata.json: загрузчик модели
# сверяет окружение с версиями обучения и прерывает предсказание при
# расхождении (блок 3.3 требований).
FROM python:3.12.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Прокси корпоративной сети передается сборкой (build args): pip внутри
# контейнера не видит переменные окружения хоста.
ARG HTTP_PROXY=""
ARG HTTPS_PROXY=""
ENV http_proxy=$HTTP_PROXY \
    https_proxy=$HTTPS_PROXY

COPY requirements-api.txt requirements-api.txt
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements-api.txt

ENV http_proxy="" \
    https_proxy=""

COPY api/ api/
COPY src/ src/
COPY sql/ sql/
COPY models/ models/

EXPOSE 8000

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
