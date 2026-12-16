# wifi/ - Wi-Fi access points and devices

| File | What it does |
|---|---|
| `decode.py` | Sweep 2.4 / 5 GHz channels and list every access point from its beacons |
| `watch.py` | Camp on one channel and list every device from the (never encrypted) MAC headers |
| `phy.py` | The 802.11b and 802.11a/g receivers and beacon parsing used by both |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option, `--selftest` (where offered) to check it on made-up signals with no radio. Ctrl-C stops a tool cleanly and prints its summary.

## Commands

| I want to… | Command |
|---|---|
| Find access points across 2.4 and 5 GHz | `python3 wifi/decode.py` |
| Keep sweeping, both antennas | `python3 wifi/decode.py --loop --dual` |
| One band / specific channels | `python3 wifi/decode.py --bands 2.4` / `--channels 1 6 11` |
| Camp on one channel, list every device | `sudo python3 wifi/watch.py --channel 7` |
| A 5 GHz channel | `sudo python3 wifi/watch.py --channel 36 --band 5` |
| Only one access point's devices | `sudo python3 wifi/watch.py --channel 6 --bssid aa:bb:cc:dd:ee:ff` |

### Wi-Fi access points: `wifi/decode.py`

    python3 wifi/decode.py                      # UK 2.4 GHz (ch 1-13) + 5 GHz channels, one sweep
    python3 wifi/decode.py --loop --dual        # keep sweeping, both antennas (Ctrl-C to stop)
    python3 wifi/decode.py --bands 2.4          # one band (2.4, 5, or 6 = the first 6 GHz channels)
    python3 wifi/decode.py --channels 1 6 11    # only these channels
    python3 wifi/decode.py --selftest           # check the decoders on made-up signals (no radio)

Every access point broadcasts a beacon about 10 times a second, unencrypted: network name, MAC address (BSSID),
channel, security (Open / WEP / WPA / WPA2 / WPA3 / Enterprise), country, supported standards (b/g/n/ac/ax)
and often its make and model (WPS). Each channel is recorded for 0.25 s and searched for 802.11b frames
(1-2 Mbps, used by nearly all 2.4 GHz beacons) and 802.11a/g frames (6-54 Mbps, every 5 GHz beacon). Only
beacons and probe responses whose checksum is correct are kept; network traffic is not decoded (encrypted, and
illegal to intercept). The radio is kept open between channels (`--radio cli` to use bladeRF-cli instead).

Output: a NEW line per access point, a table per sweep, ~/field/wifi_aps.csv, and
~/field/pcap/wifi_<time>.pcapng (802.11 + radiotap: Wireshark shows channel, rate, SNR and decodes every beacon;
the packet comment gives the UTC time). The 2750 MHz low-pass filter blocks 5 GHz - use an unfiltered antenna.
The table also gives each access point's channel width (20/40/80/160 MHz) and maker (from its MAC address, with
the IEEE list: `sudo apt install ieee-data`, part of setup/ubuntu.sh; random MACs are marked - extra networks and
phone hotspots), reveals hidden network names when a probe response is heard, and warns when one network name
is used by access points with different security.
Files: `wifi/decode.py` (sweep, tables), `wifi/phy.py` (the 802.11b and 802.11a/g receivers, beacon parsing).

### Wi-Fi watch - one channel, every device - wifi/watch.py

Camps on one Wi-Fi channel (wifi/decode.py sweeps to find networks; this stays put). It reads the MAC header of
every frame - which is never encrypted - so it lists every device on the channel, its maker, whether it is an
access point or a client, and who it talks to. It also flags devices that beat steadily (a camera or doorbell
pinging its access point), which are the ones worth direction-finding, and prints the df/blade.py command for the
strongest one.

    python3 wifi/watch.py --selftest
    sudo python3 wifi/watch.py --channel 7                 # 2.4 GHz channel 7
    sudo python3 wifi/watch.py --channel 36 --band 5
    sudo python3 wifi/watch.py --channel 6 --bssid aa:bb:cc:dd:ee:ff   # only one access point's devices

Devices are logged to ~/field/wifi_watch.csv.
