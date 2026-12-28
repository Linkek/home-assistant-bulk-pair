# Bulk Pair for Home Assistant

Scan a stack of Matter labels on your phone, turn on the bulbs, then start a single queue. Home Assistant works through it even after you close the page. For Zigbee, open a short joining window and put several devices into pairing mode.

[**Add this repository to Home Assistant**](https://my.home-assistant.io/redirect/supervisor_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FLinkek%2Fhome-assistant-bulk-pair)

## Install

1. On Home Assistant OS, follow the link above and confirm **Add**. Alternatively, open the app store under Settings → Apps (formerly Add-ons), open the repositories menu and paste `https://github.com/Linkek/home-assistant-bulk-pair`.
2. Find **Bulk Pair**, choose **Install** and wait for the local build. The first install needs internet access to download the base image and packages.
3. Choose **Start**, then **Show in sidebar**. Open Bulk Pair as an administrator. Use HTTPS for the camera, or select photos from your phone.

The app requires Home Assistant Core API access, which carries administrator privileges. Review [the permissions and privacy notes](matter_queue/DOCS.md) before installation. It does not need a personal access token or a published port.

## Pick the path that fits each device

| Device | What to do |
| --- | --- |
| New Matter device | Select **New device**. Scan individual labels, select multiple photos with one label per picture, or paste one code per line. |
| Already in Google Home or another Matter app | Open a new sharing window there for each device. Select **Already paired** and enter its temporary code. Start promptly. |
| Mixed or unknown labels | **Find devices** checks what is currently advertising. Recent matches move up the queue. An ID is a hint, and a label alone cannot tell you which app owns the device. |
| Zigbee using ZHA | Select **Zigbee**, confirm a two-minute join window and put your devices in pairing mode. Close the window early when finished. |
| Bluetooth, network or USB discovery | **Discovered** lists pending setups by integration. Complete the required steps in Home Assistant. |

The queue gives priority to time-limited sharing codes, then recent discovery matches. **Identify** helps locate dimmable Matter lights after pairing. A failed entry can be retried without rescanning. There is no Google account import or automatic factory reset.

<img src="docs/mobile.png" width="320" alt="Bulk Pair on a phone with one synthetic example label ready to pair">

## Requirements and testing

- Home Assistant OS with Supervisor. The app builds on amd64 and targets aarch64. Only amd64 has been tested on hardware.
- For Matter, use the official Matter Server app on its standard internal endpoint. New wireless devices need a compatible Bluetooth path and the correct Thread or Wi-Fi credentials in Matter Server. Thread also needs a reachable border router. See the [setup guide](matter_queue/DOCS.md).
- Zigbee joining uses ZHA. Zigbee2MQTT and Z-Wave inclusion are outside this release.
- The [tests](test_queue.py) use synthetic labels, a simulated camera and a simulated commissioning service. To run them with Python 3.12 and Chrome installed, run `python -m pip install -r requirements-test.txt`, then `python -m unittest -v test_queue`.

## License

MIT. The bundled [jsQR](https://github.com/cozmo/jsQR) decoder retains its [Apache 2.0 license](matter_queue/LICENSE.jsQR). The app includes the decoder locally and makes no analytics requests.
