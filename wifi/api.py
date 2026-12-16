"""Front door to wifi/: 802.11b (DSSS) and 802.11a/g (OFDM) beacons from samples.

    import wifi.api as WIFI

    WIFI.channel_mhz("2.4", 6)                         -> 2437
    frames = WIFI.decode_dsss(x22msps)                 -> [{psdu, start, rate, snr_db, ...}]
    frames = WIFI.decode_ofdm(x20msps)                 -> [{psdu, start, rate, snr_db, cfo_hz, ...}]
    WIFI.parse_beacon(frame["psdu"])                   -> {bssid, ssid, channel, security, ...} or None
    WIFI.test_beacon(bssid, ssid, ch) + WIFI.ofdm_tx / WIFI.dsss_tx   -> synthetic signals (for tests)

The full scanner (channels, radio, CSV, pcap) is the wifi/decode.py program. Needs numpy."""
from wifi.decode import ch_freq as channel_mhz, decode_frames   # noqa: F401
from wifi.phy import (beacon_frame as test_beacon, dsss_decode as decode_dsss, dsss_tx,  # noqa: F401
                      ofdm_decode as decode_ofdm, ofdm_tx, parse_mgmt as parse_beacon)

__all__ = [
    "channel_mhz", "decode_dsss", "decode_frames", "decode_ofdm", "dsss_tx", "ofdm_tx", "parse_beacon",
    "test_beacon",
]
