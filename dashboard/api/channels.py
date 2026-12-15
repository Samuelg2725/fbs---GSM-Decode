"""Channel number -> MHz and band for every technology; a cell's identity as text."""


def _ident_text(tech, x):
    if not x:
        return ""
    if tech == "LTE":
        return "Cell ID %s eNB %s/%s TAC %s %s" % (x.get("cell_id"), x.get("enb"), x.get("sector"), x.get("tac"),
                                                   x.get("operator") or "")
    if tech == "NR":
        return "NCI %s TAC %s %s" % (x.get("nci"), x.get("tac"), x.get("operator") or "")
    if tech == "UMTS":
        return "Cell ID %s (RNC %s C-ID %s) LAC %s %s" % (x.get("cell_id"), x.get("rnc"), x.get("cid"), x.get("lac"),
                                                          x.get("operator") or "")
    return "Cell ID %s LAC %s %s" % (x.get("cid"), x.get("lac"), x.get("operator") or "")



# 3G downlink bands: (first UARFCN, last UARFCN, offset MHz, band) - F = offset + UARFCN / 5
UMTS_DL = ((10562, 10838, 0, "I"), (9662, 9938, 0, "II"), (1162, 1513, 1575, "III"), (1537, 1738, 1805, "IV"),
           (4357, 4458, 0, "V"), (2937, 3088, 340, "VIII"), (712, 763, 735, "XIX"))



def umts_band(chan):
    for lo, hi, off, b in UMTS_DL:
        if lo <= chan <= hi:
            return b, off + chan / 5.0
    return None, None



def _mhz(tech, chan):
    if tech == "UMTS":
        try:
            return umts_band(int(chan))[1]
        except (TypeError, ValueError):
            return None
    try:
        if tech == "LTE":
            import lte.decode as L
            return L.earfcn_to_mhz(int(chan))
        import df.blade as D
        return D.gsm_arfcn_to_mhz(int(chan)) if tech == "GSM" else D.nr_arfcn_to_mhz(int(chan))
    except Exception:                                    # noqa: BLE001
        return None
