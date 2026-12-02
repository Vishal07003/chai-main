#!/bin/sh
# Background jobs. Every 5 minutes: partner alerts and the owner's daily reminder (neither sends twice).
# Once per India day: the scheduled orders, then a backup. If the server was off at midnight, they run when it is back.
# Orders must not be made more often: changing a delivery time during the day would make a second order.
once_a_day() {  # once_a_day <name> <command...>
  mark="/data/.last-$1"; day=$(TZ=IST-5:30 date +%F); shift
  [ "$(cat "$mark" 2>/dev/null)" = "$day" ] || { "$@" && echo "$day" > "$mark"; }
}
while :; do
  once_a_day orders python manage.py generate_daily_scheduled_orders
  once_a_day backup python deploy/backup.py
  python manage.py process_schedule_notifications
  python manage.py send_daily_business_reminder --check-time
  sleep 300
done
