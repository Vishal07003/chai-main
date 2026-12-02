"""Exits with an error if the app doesn't answer. Sends a real hostname because Django refuses others."""
import os
import urllib.request

host = os.environ['DJANGO_ALLOWED_HOSTS'].split(',')[0].strip()
urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/api/v1/', headers={'Host': host}), timeout=4)
