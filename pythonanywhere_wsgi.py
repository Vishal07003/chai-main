# ==============================================================================
# Chai Flow — PythonAnywhere WSGI Configuration Template
# ==============================================================================
# In PythonAnywhere Web tab, set the WSGI configuration file path:
# /var/www/<your-pythonanywhere-username>_pythonanywhere_com_wsgi.py
#
# Replace `<your-username>` with your actual PythonAnywhere account username.
# ==============================================================================

import os
import sys

# 1. Path to your cloned project directory
project_home = '/home/chaiflow/chai-main'
if project_home not in sys.path:
    sys.path.insert(0, project_home)

activate_this = '/home/chaiflow/.virtualenvs/chaiflow-venv/bin/activate_this.py'
if os.path.exists(activate_this):
    with open(activate_this) as f:
        exec(f.read(), dict(__file__=activate_this))

# 3. Environment variables (Can also be set in .env in project root)
os.environ['DJANGO_SETTINGS_MODULE'] = 'chaiflow_backend.settings'
os.environ['DJANGO_DEBUG'] = 'False'

# 4. Import Django WSGI handler
from django.core.wsgi import get_wsgi_application
application = get_wsgi_application()
