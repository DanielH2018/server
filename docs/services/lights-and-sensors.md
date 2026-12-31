# Lights and Sensors

What to try first when a lamp, a sensor or the remote in the bedroom does not do what it should. Home
Assistant (<span class="fqdn" data-host="home-assistant">home-assistant.&lt;domain&gt;</span>) decides, and Zigbee2MQTT (<span class="fqdn" data-host="zigbee2mqtt.local">zigbee2mqtt.local.&lt;domain&gt;</span>) carries
the radio messages. To see which devices answer, open Zigbee2MQTT and read the *Availability* column.
The Tap Dial, the remote with the round dial, reads offline for about an hour of every two, which is
normal.

| What you see | First thing to try |
|---|---|
| One lamp is wrong or does not answer | Cut its power for ten seconds. Then press button 1 on the Tap Dial twice |
| Every lamp is dead | Check that the lamps have power. Then restart Zigbee2MQTT: `sudo k3s kubectl -n homelab rollout restart deploy/zigbee2mqtt --field-manager=homelab-operator`, on daniel-box |
| The room stays dark when you walk in | In a room that is bright enough, this is meant. Otherwise hold button 1 to go back to automatic |
| The Tap Dial does nothing | Press it twice, a few seconds apart. Then change its battery |
| The fan starts or stops by itself | It follows the temperature. Turn the dial to take over, and press button 4 to go back to automatic |
| "Sensor offline" on the phone | The air sensor, the presence sensor or the fan has sent nothing for 5 minutes. Check its power or its battery |
| A battery message | Change the battery. The devices are in the table below |
| "Zigbee bridge offline" | Zigbee2MQTT or the network box of the radio is down. Check that the box has power and its network cable |

No message comes for a lamp or for the window sensor that goes offline.

## Batteries

| Device | Battery |
|---|---|
| Light sensor (Aqara T1) | CR2450 |
| Presence sensor (Aqara FP300) | Read the type inside the lid |
| Remote (Hue Tap Dial) | Read the type inside the lid |
| Window sensor | Read the type inside the lid |

A message comes for each of the four before its battery is empty.

`k8s/roles/home-assistant/docs/` in the repository has the rules behind the lights and the fan.
