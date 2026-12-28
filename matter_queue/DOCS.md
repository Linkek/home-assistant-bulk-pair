# Using Bulk Pair

Choose phone pairing for a nearby device or server pairing for a batch. For server pairing, keep new devices close to a Bluetooth adapter or proxy used by Home Assistant.

## Pair with your phone

Use the [Home Assistant Companion app](https://www.home-assistant.io/integrations/matter/) if your phone is closer to the bulbs than the server's Bluetooth adapter. Keep Bluetooth enabled and connect to your home Wi-Fi. For Thread bulbs, the phone needs the correct Thread credentials and a reachable border router.

1. Open **Bulk Pair → Phone Bluetooth**. A Bluetooth match means a recent signal fits one saved QR label by vendor, product and match ID. It cannot tell you the room. You can choose either match if both bulbs are powered. If the server cannot hear a bulb, expand **Other saved labels**.
2. Tap **Use phone**. This reserves one scan and pauses server pairing. Tap **Copy setup number** or press and hold the number to copy it. Keep the clipboard private.
3. Tap **Open Matter setup**. Choose the new-device option and use manual entry or **More options** to paste the number. If the link does not open the native flow, use Add Matter device in the Companion app. Clear the number from your clipboard afterward.
4. Return to Bulk Pair and allow time for the new node to appear. Use **Identify** on supported lights to find the fixture, then choose **Link scan** for the bulb you just paired. Only newly registered nodes matching the label's available model information are offered. Check carefully if several match.
5. If setup failed, choose **Cancel attempt**. The saved code stays in Check for review. Canceling the reservation does not unpair any device.

Phone pairing runs one device at a time. The app opens Home Assistant's setup screen without putting a code in the URL. Your phone handles initial Bluetooth pairing. Nearby discovery, Watch fixture and the parallel queue still use the server. Devices already paired to another platform need a sharing code from that platform.

## Matter

For server pairing, configure the [Matter integration](https://www.home-assistant.io/integrations/matter/) and its official server. Enable the BLE proxy option in compatible Matter Server versions and restart Matter Server. Check that the server has the right credentials for your device. A preferred [Thread network](https://www.home-assistant.io/integrations/thread/) in Home Assistant does not necessarily mean Matter Server already has its dataset. Bulk Pair does not read or change your network passwords.

While the panel is open or a batch is running, Bulk Pair checks Home Assistant's Bluetooth advertisements about every five seconds. It keeps only Matter setup data in memory and shows signal strength in dBm. A less negative value means a stronger signal at the receiver. **Find devices** also requests a snapshot from Matter Server. Bluetooth signals count as recent for 25 seconds and Matter Server results for 60 seconds. Earlier sightings can appear for up to 15 minutes. A signal can disappear sooner if the scanner drops it.

**In Home Assistant** lists registered Matter nodes and their reported availability. One device may produce several signals. A device outside this controller with pairing closed can be invisible. Manual codes only have a short match ID. Even a full QR match is a hint until commissioning succeeds.

**Already paired** uses on-network pairing. In [Google Home](https://support.google.com/googlehome/answer/13127223), open the device settings and choose **Linked Matter apps & services → Link apps & services → Use pairing code**. Use that fresh code here. If it expires, remove the old entry and generate another. The original factory label cannot reopen a closed pairing window.

**Start pairing** takes the current ready entries and includes retries by default. Uncheck **Include failed entries** to skip them. Choose **Pair recent QR matches** to try only recently detected full QR matches, or **Retry failed only** to work through failures. Later scans wait for the next batch. Stop lets active attempts finish.

Sharing codes go first, then recent matches. **Fast search** requests 12 seconds for discovery of new labels without recent signals on compatible servers. Recent matches and sharing codes get 40 seconds. Only an explicit discovery miss on a short search gets one longer 40-second pass at the end. These limits cover discovery and the initial pairing session. Commissioning can take longer. Turn Fast search off for a single 40-second search. Entries marked **Check** need individual review before requeueing. Removing an entry forgets its fingerprint and keeps the device in Home Assistant.

**Watch fixture** runs on the server for up to 15 minutes. It takes the current new-device QR labels, including failed ones if selected. It waits for fresh Bluetooth signals after you tap the button, prioritizes stronger signals and tries each unique match once. It skips sharing codes, manual codes, ambiguous matches and entries marked Check or Paired. Stop ends the watch after active attempts finish. A restart ends the watch.

For a shared KAJPLATS fixture, start watching and switch the fixture off and on **once**. Leave it on. Unpaired bulbs have another 15 minutes. Paired bulbs retain their pairings. A factory reset removes existing pairings even if you never finish setup. See the [GU10 575 lm manual](https://www.ikea.com/cz/en/manuals/kajplats-led-bulb-gu10-575-lumen-smart-white-spectrum__AA-2672141-1-100.pdf).

For [IKEA KAJPLATS](https://www.ikea.com/pt/en/customer-service/knowledge/articles/558c7a4b-fefd-4a71-9613-d206c47e1493.html), turn an unpaired bulb off and on to reopen its setup window. To factory reset, start with the bulb on and switch off and on six times quickly. **Every affected bulb on that circuit can lose its pairings.** Isolate the bulb or use sharing if possible.

## Scanned codes

Expand **Scanned codes** to review each saved scan, its status and any linked node. **Show** reveals one code for 30 seconds. QR labels show their manual number and the original setup payload. Keep both private. Before pairing, select **Keep encrypted after pairing** for any original label you want to keep. Temporary sharing codes are erased on success. A previously erased code cannot be recovered here.

**Forget scan** deletes the queue entry, its fingerprint and any retained code. It leaves the device in Home Assistant.

## Removing devices

Expand **In Home Assistant** and check the name and Matter node number. Offline devices appear first. Choose **Remove device** and confirm to remove a single Matter node from this controller. Automations that use its entities may break. If the device is offline, the controller can forget it without contacting it. It may still have the old pairing and need a reset before reuse. Check other platforms before resetting. The app excludes bridges and blocks removal during pairing.

## Two at a time

**Pair up to two at once** is experimental and defaults on for Matter Server schema 15 or newer. The app can submit two distinct new-device QR labels concurrently, including in Watch fixture. Manual and sharing codes run alone. Labels with the same match ID run separately. A timeout or busy response reduces the rest of the batch to one at a time. If radio coverage is poor or results are worse, disable the option before the next batch. The controller and Bluetooth hardware determine actual throughput.

## Zigbee and other discoveries

Zigbee joining uses [ZHA permit](https://www.home-assistant.io/integrations/zha/). Nearby devices can join during the window. Supervise it and close it when done. The timer reflects this app's request. Other controllers and restarts can affect the actual state. The list compares registered ZHA devices with those present when you started. Existing devices that rejoin may not appear as new.

Discovered shows counts for pending Home Assistant integration flows. Open Integrations to review them and complete any required PIN, account or physical confirmation.

## Scan and name lights

Open Bulk Pair over HTTPS and allow camera access. If the preview stays blank, tap **Take photo** or **Choose photos**. A reverse proxy must allow the camera on the Home Assistant origin. A policy of `camera=()` blocks live video.

Scroll to **Paired lights**. Give newly paired devices a few seconds to appear. Use **Identify** on supported Matter lights, then tick the boxes in the order you want. **Select all** uses list order across Matter and ZHA. Enter a name such as Kitchen Counter and check the numbered previews. Choose **Rename** to update up to 100 device names. Entity IDs and custom entity names stay unchanged. If a batch stops partway through, check the saved names before retrying with the next starting number.

## Privacy and permissions

Only install apps you trust. Home Assistant grants administrator-level access through the [Core API](https://contributors.home-assistant.io/apps/reference/configuration/). Bulk Pair uses it to check services, read Bluetooth advertisement snapshots, read the device and entity registries, rename selected devices, list pending discoveries and request timed ZHA joining. The app uses Supervisor ingress and the internal Matter Server WebSocket. It has no published host port or direct access to Home Assistant's configuration folder.

Photos and video are processed in the browser. The browser sends decoded codes to your Home Assistant server. The app encrypts pending codes in SQLite, keeps its encryption key in the same private app data directory and deletes each encrypted value on success unless you explicitly keep that label. A keyed fingerprint stays until removal. Anyone with the whole backup could decrypt pending and retained codes. Protect backups, avoid sharing debug logs or QR labels, and remove failed entries you no longer need. The developer receives no codes or telemetry.
