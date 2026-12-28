# Using Bulk Pair

Start with two devices. Keep new devices close to a Bluetooth adapter or proxy used by Home Assistant. The phone reads the label. The server handles pairing.

## Matter

For new devices, configure the [Matter integration](https://www.home-assistant.io/integrations/matter/) and its official server. Enable the BLE proxy option in compatible Matter Server versions and restart Matter Server. Check that the server has the right credentials for your device. A preferred [Thread network](https://www.home-assistant.io/integrations/thread/) in Home Assistant does not necessarily mean Matter Server already has its dataset. Bulk Pair does not read or change your network passwords.

**Find devices** shows a snapshot of nearby commissionable devices, not all paired lights. Results expire after 90 seconds. A missing result does not prevent scanning. The device discovery number can repeat and manual codes contain only a short form. Matter Server verifies the pairing code. Scanning the same QR twice is skipped, but different encodings of one device may appear separately.

**Already paired** uses on-network pairing. In [Google Home](https://support.google.com/googlehome/answer/13127223), open the device settings and choose **Linked Matter apps & services → Link apps & services → Use pairing code**. Use that fresh code here. If it expires, remove the old entry and generate another. The original factory label cannot reopen a closed pairing window.

**Start pairing** starts the current ready entries. Later scans wait for the next run. Stop lets the current pairing finish. Retry moves a failure back to Ready. If a timeout or restart leaves an uncertain result, check the device list before retrying. Removing a queue entry does not remove a paired device.

For [IKEA KAJPLATS](https://www.ikea.com/pt/en/customer-service/knowledge/articles/558c7a4b-fefd-4a71-9613-d206c47e1493.html), turn an unpaired bulb off and on to reopen its setup window. To factory reset, start with the bulb on and switch off and on six times quickly. **Every affected bulb on that circuit can lose its pairings.** Isolate the bulb or use sharing if possible.

## Zigbee and other discoveries

Zigbee joining uses [ZHA permit](https://www.home-assistant.io/integrations/zha/). Nearby devices can join during the window. Supervise it and close it when done. The timer reflects this app's request. Other controllers and restarts can affect the actual state. The list compares registered ZHA devices with those present when you started. Existing devices that rejoin may not appear as new.

Discovered shows counts for pending Home Assistant integration flows. Open Integrations to review them and complete any required PIN, account or physical confirmation.

## Scan and name lights

Open Bulk Pair over HTTPS and allow camera access. If the preview stays blank, tap **Take photo** or **Choose photos**. A reverse proxy must allow the camera on the Home Assistant origin. A policy of `camera=()` blocks live video.

Scroll to **Paired lights**. Give newly paired devices a few seconds to appear. Use **Identify** on supported Matter lights, then tick the boxes in the order you want. **Select all** uses list order across Matter and ZHA. Enter a name such as Kitchen Counter and check the numbered previews. Choose **Rename** to update up to 100 device names. Entity IDs and custom entity names stay unchanged. If a batch stops partway through, check the saved names before retrying with the next starting number.

## Privacy and permissions

Only install apps you trust. Home Assistant grants administrator-level access through the [Core API](https://contributors.home-assistant.io/apps/reference/configuration/). Bulk Pair uses it to check services, read the device and entity registries, rename selected devices, list pending discoveries and request timed ZHA joining. The app uses Supervisor ingress and the internal Matter Server WebSocket. It has no published host port or direct access to Home Assistant's configuration folder.

Photos and video are processed in the browser. The browser sends decoded codes to your Home Assistant server. The app encrypts pending codes in SQLite, keeps its encryption key in the same private app data directory and deletes the encrypted value on success. A keyed fingerprint stays until removal. Anyone with the whole backup could decrypt pending codes. Protect backups, avoid sharing debug logs or QR labels, and remove failed entries you no longer need. The developer receives no codes or telemetry.
