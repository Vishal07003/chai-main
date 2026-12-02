FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Settings must load to collect the admin's styles; this throwaway key is never used at runtime
RUN DJANGO_DEBUG=True JWT_SIGNING_KEY=build-only python manage.py collectstatic --noinput
EXPOSE 8000
CMD ["sh", "deploy/start.sh"]
