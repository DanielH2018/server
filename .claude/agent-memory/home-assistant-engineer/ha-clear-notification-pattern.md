---
name: ha-clear-notification-pattern
description: How to clear a DELIVERED Android push in this repo (message clear_notification + data.tag), why persistent_notification.dismiss isn't enough, and how bedroom_away clears on arrival.
metadata:
  type: project
---

Clearing a bedroom alert has TWO surfaces, and they need TWO different calls:
- **HA UI persistent_notification** (the pierce/watch/pushed-while-away visibility fallback, id = `tag`):
  cleared by `persistent_notification.dismiss` with `notification_id: <tag>`.
- **Delivered Android phone push** (companion app, carried `data.tag: <tag>`): NOT touched by
  `persistent_notification.dismiss`. Clear it by re-sending the SAME notify service a magic message:
  ```yaml
  - service: notify.mobile_app_pixel_9_pro
    continue_on_error: true
    data:
      message: clear_notification
      data:
        tag: <tag>
  ```
  `clear_notification` is a no-op when nothing's showing (safe to fire unconditionally). Put it LAST in
  its sequence. `continue_on_error: true` covers a failed delivery only: a re-paired phone renames the
  `notify.mobile_app_*` slug, and HA re-raises the resulting ServiceNotFound even under
  `continue_on_error`, so it aborts every step after the notify.
  `tests/alerts/test_notify_runs_after_state_changes.py` fails on a state change placed after any notify.

`notify.mobile_app_pixel_9_pro` is the phone notify service (used by `bedroom_notify`
files/scripts/alerts.yaml + `bedroom_flush_held_notifications` in files/automations/alerts.yaml). `bedroom_notify` is NOT the right tool for a
clear (it always sends a title/message push + runs away-hold logic) — call the notify service directly.

**bedroom_away recovery:** the away "🏠 Left on" push (tag `bedroom_away`, `alert_class:
away_only` so it is never held and lands as a real push) clears on a "Turn back on" tap. A genuine
away (you don't tap) would strand it, so `automation.bedroom_arrive_home` dismisses the *persistent
note* and sends the `clear_notification` above for the *phone push*, after the fan/light resume. It
cannot be live-fired without a real person.daniel→home GPS transition. `bedroom_notify`'s away-hold
recovery branch cancels the held alert in `sensor.bedroom_held_alerts` and dismisses `{{ tag }}`, so
watch-tier visibility notes are not stranded (`k8s/roles/home-assistant/files/scripts/alerts.yaml`).
