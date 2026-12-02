# Basant Foods Backend (Django REST Framework)

This backend serves the **Chai-Flow-app** (React Native / Expo frontend).

---

## 🚀 Quick Start

### 0. Configure
```bash
pip install -r requirements.txt
cp -n .env.example .env   # then fill in the values (-n never overwrites an existing .env)
```
- **Local development:** set `DJANGO_DEBUG=True`. `JWT_SIGNING_KEY` is always required.
- **Production:** set `DJANGO_SECRET_KEY`, `JWT_SIGNING_KEY`, `DJANGO_ALLOWED_HOSTS` (real hostnames) and
  `TWOFACTOR_API_KEY`. The server won't start without the first three, and OTP login needs the last one.
  Use HTTPS, or admin login won't work. Behind nginx, also set `NUM_PROXIES=1`.

### 1. Run migrations
```bash
python manage.py migrate
```

### 2. Create the owner
```bash
python manage.py create_owner
```
The owner logs in with an SMS code, in the app and in the owner panel.

### 3. Run the development server
```bash
python manage.py runserver 0.0.0.0:8000
```

> **Note for React Native / Physical Devices / Emulators:**
> Running on `0.0.0.0:8000` allows access from:
> - Android Emulator: `http://10.0.2.2:8000/api/v1/`
> - iOS Simulator / Local PC: `http://localhost:8000/api/v1/`
> - Physical Phone (on same Wi-Fi): `http://<YOUR_PC_LOCAL_IP>:8000/api/v1/`

---

## 🖥️ Owner panel

Open `/panel/` (for example `http://localhost:8000/panel/`) and log in as the owner. It covers orders, schedules,
customers and their logins, bills and payments, products, delivery partners and logins, so day-to-day work doesn't
need Django admin. It is plain HTML, CSS and JavaScript in `panel/`: there is nothing to build.

**Customer logins:** there is no public sign-up. Open a customer in the panel, choose **Create login**, and give them
the user ID and password. The password is shown only once. They log in with `POST /api/v1/auth/token/`.

---

## 🚢 Live server

Live at https://pos.nerdtech.in/panel/, running in Docker from `~/app/pos`. The database, photos and backups are in
`~/app/pos/data`, outside the containers. **Never delete that folder, and never replace `.env` with a local copy.**

```bash
cd ~/app/pos
docker compose up -d --build                                  # after updating the code
docker compose logs -f web jobs                               # logs
docker compose exec web python manage.py create_owner         # first owner
docker compose exec web python deploy/backup.py               # back up now
```

- `web` backs up the database before migrations. `jobs` makes the day's scheduled orders and a backup once per India
  day, and sends alerts every 5 minutes. The newest 30 backups are kept, **on the same server**, so copy some elsewhere.
- **Restore:** `docker compose down`, move `data/db.sqlite3` and any `db.sqlite3-wal` / `db.sqlite3-shm` somewhere
  safe, copy a backup to `data/db.sqlite3`, then `docker compose up -d`.
- **Push notifications:** put the Firebase key at `data/firebase-service-account.json`, then `docker compose restart`.
- **Web server:** another project's nginx container owns ports 80 and 443. `~/app/pos-proxy/sync.sh` (cron) adds only
  our site to it and renews our certificate. Don't start the server's own nginx, and don't join that project's network.

---

## 📡 API Endpoints

### 🔐 Authentication (`accounts/`)
- `POST /api/v1/auth/token/` - Get JWT tokens (`access` & `refresh`)
- `POST /api/v1/auth/token/refresh/` - Refresh JWT token
- `GET /api/v1/accounts/profile/` - Current user profile
- `GET /api/v1/accounts/users/`, `PATCH /api/v1/accounts/users/{id}/` - List logins, turn one on or off (Owner)
- `POST /api/v1/customers/{id}/login/` - Create a customer's login or set a new password (Owner)
- `PATCH /api/v1/customers/{id}/login/` - Turn a customer's login on or off (Owner)

### ☕ Products & Menu (`products/`)
- `GET /api/v1/products/categories/` - List categories
- `GET /api/v1/products/items/` - List all chai & snack items
- `POST /api/v1/products/items/` - Add new product (Owner)

### 📦 Orders (`orders/`)
- `GET /api/v1/orders/` - List orders
- `POST /api/v1/orders/` - Place new order
- `GET /api/v1/orders/{id}/` - Order details
- `PATCH /api/v1/orders/{id}/` - Update order status (Pending -> Accepted -> Delivered)

### 🚴 Deliveries (`deliveries/`)
- `GET /api/v1/deliveries/` - List delivery tasks
- `PATCH /api/v1/deliveries/{id}/` - Update delivery status / GPS coordinates

