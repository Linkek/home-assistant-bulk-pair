# 1.5.0

- Show matching scans first and hand off one setup number at a time to the Companion app through manual entry.
- Reserve the scan across restarts and confirm the newly added device after identification.

# 1.4.0

- Review scans and reveal one setup code for 30 seconds. Optionally keep an encrypted label after pairing.
- Show offline Matter nodes first and confirm removal separately from forgetting a scan.
- Try two distinct QR labels at once on compatible servers, with a fallback to one after connection errors.

# 1.3.1

- Watch a fixture for 15 minutes and try each newly detected QR match once.
- Show Bluetooth setup signals, signal age, possible queue matches and registered Matter nodes.
- Prioritize fresh signals and add a faster first search with one longer pass for discovery misses.
- Run recent QR matches or failures separately. Show attempts and keep uncertain results out of bulk retries.

# 1.2.0

- Scan with a live preview or take a photo when camera access is blocked.
- Preview and apply numbered Home Assistant device names for Matter and ZHA lights.

# 1.1.1

First public release. Scan or paste Matter setup codes, prioritize shared devices, identify lights and open a timed ZHA joining window. Review pending Bluetooth and network discoveries in Home Assistant.
