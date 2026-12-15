"""Channel number -> frequency for 2G ARFCN, 5G GSCN and NR-ARFCN."""



def gsm_arfcn_to_mhz(n):
    """GSM downlink centre of an ARFCN (900 and DCS 1800), in MHz, or None."""
    if 1 <= n <= 124:
        return 935.0 + 0.2 * n                       # P-GSM 900: 935.2 - 959.8
    if 975 <= n <= 1023:
        return 935.0 + 0.2 * (n - 1024)              # E-GSM 900: 925.2 - 934.8
    if 512 <= n <= 885:
        return 1805.2 + 0.2 * (n - 512)              # DCS 1800: 1805.2 - 1879.8
    return None



def gscn_to_mhz(g):
    """5G synchronisation raster (TS 38.104): GSCN -> SSB centre frequency in MHz."""
    if g < 7499:
        nn, m = (g + 1) // 3, (g + 1) % 3 * 2 + 1
        return (nn * 1200e3 + m * 50e3) / 1e6
    return 3000.0 + (g - 7499) * 1.44



def nr_arfcn_to_mhz(a):
    """5G global frequency raster (TS 38.104): NR-ARFCN -> frequency in MHz (as in the neighbour lists)."""
    if a < 600000:
        return a * 5 / 1000.0
    return 3000.0 + (a - 600000) * 15 / 1000.0
