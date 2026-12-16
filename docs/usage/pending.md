---
tags:
  - usage
  - assist
  - voice
description: Keep notifications available for Assist, Companion app buttons and automations until somebody clears them.
---
# Pending notifications

A washer finishes while you're outside. Your phone gets a push and a light in the kitchen comes on. Later, ask **“Read my notifications”** and then **“Clear the laundry notification”**. Everyone sharing that notification sees it clear.

## Send a reminder

Use **Supernotify → Notify** and expand **Pending notifications**, or use this action in the washer automation.

```yaml
action: supernotify.notify
data:
  notification_id: laundry_finished
  title: Laundry
  message: The washing machine has finished.
  persistent: true
  pending_for: household
  clear_on_read: false
  expires_in: "04:00:00"
  mobile_ack: true
```

* Choose a stable `notification_id` and a short, distinct title. Reusing the ID replaces the active message, resets its read flag and starts a fresh expiry period. Use different IDs for independent reminders.
* A reminder becomes pending after at least one successful live delivery. The usual routing, snooze and duplicate checks still apply. A simulation, suppressed duplicate or failed delivery leaves pending state unchanged. Use `force_resend: true` to send identical text again within the duplicate window.
* Omit `expires_in` to wait indefinitely. Supernotify stores the message, audience, read flag and deadline in Home Assistant storage. Restarting preserves the deadline. Overdue items expire on load.
* Set `clear_on_read: true` to acknowledge when a read response is generated. Assist cannot confirm that someone heard the audio. Leave this off for reminders that need explicit confirmation.
* For a Companion app push, `mobile_ack: true` adds **Acknowledge** and **Dismiss**. Leave room for two buttons within the phone's action limit. Old buttons cannot clear a replacement. Swiping away a push does not dismiss the pending item.
* Existing archive settings control delivery history. Clearing a reminder leaves archived deliveries intact, with `pending_id` linking each delivery to its reminder. The archive and Home Assistant's own persistent notification panel have separate retention and dismissal controls.

## Choose who can read and clear it

An untargeted reminder defaults to `household`. Any household request can read or clear it. For explicit delivery targets, supply `pending_for` to choose the audience deliberately.

Use `pending_for: person.alice` for a configured person. Link their Home Assistant user for account-based access. Without an explicit target this also targets Alice. An explicit delivery target controls initial delivery independently. Check your routing, especially for shared speakers. An active ID cannot switch audiences.

Personal reminders are visible to the matching user. Requests without a matching user, including unattended automations, see household items only. Assist requests with a satellite or device ID ignore the device account for pending notifications. They see household items unless you configure speaker matching below. Avoid connecting a shared client that omits device identity using a personal account. Personal titles and messages are omitted from lifecycle events. IDs and recipient entity IDs remain visible, so keep sensitive information out of IDs. Home Assistant administrators, traces, delivery channels and storage may still have access to the original content.

## Personal reminders on shared speakers

For a Dot used by several people, Supernotify can ask [Voice Match Speaker](https://github.com/orrious/ha-voice-match-speaker/releases/tag/0.3.0-beta.1) who spoke **this sentence**. The mapping belongs to the person and works across satellites.

1. Enroll each voice in Wyoming Voice Match and enable `TAG_SPEAKER=true`. Keep Whisper downstream. The standard proxy works without a pairing key.
2. Add `https://github.com/orrious/ha-voice-match-speaker` to HACS as a custom integration repository, enable beta versions and install **0.3.0-beta.1**. Restart Home Assistant. Add Voice Match Speaker and select your Wyoming STT source and **Home Assistant (built-in)**.
3. Select Voice Match Speaker for speech-to-text on the assistant used by the Dots. Keep **Home Assistant** as the conversation agent and enable **Built-in agent sentences** in Supernotify. No additional LLM is required.
4. Edit the Supernotify recipient for `person.alice`. Set **Voice Match Speaker** to the exact, case-sensitive enrolled label, for example `alice_office`. Clear the field to opt out. The equivalent recipient entry for YAML import is

    ```yaml
    recipients:
      - person: person.alice
        voice_match_speaker: alice_office
    ```

5. Send a test reminder using the action below. Ask “Do I have any notifications?” and “Read my notifications” from two Dots. Try another speaker before saying “Clear the library notification”.

    ```yaml
    action: supernotify.notify
    data:
      persistent: true
      notification_id: alice_library
      pending_for: person.alice
      title: Library
      message: Your library book is ready.
    ```

A unique match includes household reminders and that person's reminders, even for a person without a login. **Clear my notifications** clears both groups for everyone who can see those items, except critical alerts. An unknown, ambiguous, missing or disabled mapping gives household access only. A proxy configured to reject unknown speakers can stop the request before Assist runs.

Voice recognition can make mistakes or accept recordings. Anyone nearby can hear the response. Use this only for reminders suitable for the room. Supernotify never uses a spoken name or an AI-supplied identity to select a personal inbox. This mapping applies to built-in pending commands and the last notification check. It leaves AI tools, account-based actions, delivery routing and snoozes unchanged.

## Ask Assist

Enable **Built-in agent sentences** in [Assist settings](assist.md). English and Italian work locally.

| English | Italian | Result |
| --- | --- | --- |
| Do I have any notifications? | Quante notifiche ho? | Counts visible items, including read ones |
| Read my notifications | Leggi le mie notifiche | Reads highest priority first, oldest first within a priority |
| Read my critical notifications | Leggi le notifiche critiche | Reads only critical items |
| Repeat the last notification | Ripeti l'ultima notifica | Uses the existing last delivery command |
| Clear the laundry notification | Cancella la notifica bucato | Dismisses one exact title or ID, with underscores spoken as spaces |
| Acknowledge the laundry notification | Conferma la notifica bucato | Confirms receipt and removes the item |
| Clear my notifications | Cancella le mie notifiche | Dismisses visible non-critical items |

A name that matches multiple reminders clears none. Use a unique title or speak the ID. To clear a critical alert, name it explicitly. For AI agents, **Action tools** enables `supernotify__pending` with `list`, `read`, `acknowledge`, `dismiss` and `dismiss_all`. The agent can receive message content. Use a trusted provider.

## Manage reminders from automations

| Action | Input | Response |
| --- | --- | --- |
| `supernotify.get_pending_notifications` | Optional `priority` | `count` and `notifications`, without marking them read |
| `supernotify.mark_notification_read` | `notification_id` | Marks read and applies the clear-on-read setting |
| `supernotify.acknowledge_notification` | `notification_id` | Confirms receipt and removes the item |
| `supernotify.dismiss_notification` | `notification_id` | Removes the item without confirming receipt |
| `supernotify.dismiss_all_notifications` | None | Removes visible non-critical items |

Use a response variable for the query. The other actions optionally return the number matched as `count`. For example, resolve a reminder when the washer door opens.

```yaml
action: supernotify.dismiss_notification
data:
  notification_id: laundry_finished
```

## Drive an EchoMuse ring through ESPHome

Create a definition called `laundry` in the EchoMuse controller. Select the devices, ring pattern and sound there. This Home Assistant automation maps just one household reminder to that definition. Check the ESPHome action names against your controller's registered name.

```yaml
alias: Laundry reminder on EchoMuse
mode: queued
triggers:
  - trigger: event
    event_type:
      - supernotify_notification_created
      - supernotify_notification_updated
      - supernotify_notification_acknowledged
      - supernotify_notification_dismissed
      - supernotify_notification_expired
    event_data:
      notification_id: laundry_finished
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.person is none }}"
actions:
  - choose:
      - conditions: "{{ trigger.event.event_type == 'supernotify_notification_created' }}"
        sequence:
          - action: esphome.echomuse_controller_trigger_notification_with_text
            data:
              notification_id: laundry
              text: "{{ trigger.event.data.message[:255] }}"
      - conditions: "{{ trigger.event.event_type == 'supernotify_notification_updated' }}"
        sequence:
          - action: esphome.echomuse_controller_set_notification_text
            data:
              notification_id: laundry
              text: "{{ trigger.event.data.message[:255] }}"
    default:
      - action: esphome.echomuse_controller_clear_notification
        data:
          notification_id: laundry
```

The sixth event, `supernotify_notification_read`, leaves the ring on. With automatic clearing, an acknowledgment event follows it. Each event carries the same fields as a query item, including the stable `notification_id`, delivery `revision`, `priority`, `person`, `created`, `expires`, `read`, `clear_on_read` and `mobile_ack`. Household items also include `title` and `message`.

Events are transitions. To restore an indicator after a missed event or a controller restart, query the current items when the device becomes available and check for your ID.

```yaml
- action: supernotify.get_pending_notifications
  response_variable: pending
- condition: template
  value_template: "{{ 'laundry_finished' in pending.notifications | map(attribute='notification_id') | list }}"
```
