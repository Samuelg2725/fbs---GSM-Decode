"""Command-line target (--earfcn / --arfcn / --mhz ...) -> frequency and label."""
import lte_decode as L
from df.channels import gscn_to_mhz, gsm_arfcn_to_mhz, nr_arfcn_to_mhz


def resolve_target(args):
    """Work out the frequency to direction-find, and a label saying WHAT it is, from whichever identity was
    given (a Wi-Fi AP's MAC needs --mhz too; a cell is given by its channel number). -> (freq_mhz, label)."""
    label_bits = []
    freq_mhz = args.mhz
    if args.earfcn is not None:
        freq_mhz = L.earfcn_to_mhz(args.earfcn)
        label_bits.append("LTE EARFCN %d" % args.earfcn)
    elif args.arfcn is not None:
        freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
        label_bits.append("GSM ARFCN %d" % args.arfcn)
    elif args.nr_arfcn is not None:
        freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
        label_bits.append("5G NR-ARFCN %d" % args.nr_arfcn)
    elif args.gscn is not None:
        freq_mhz = gscn_to_mhz(args.gscn)
        label_bits.append("5G GSCN %d" % args.gscn)
    elif getattr(args, "uarfcn", None) is not None:
        label_bits.append("3G UARFCN %d" % args.uarfcn)       # args.mhz was set from it in main()
    if args.mac:
        label_bits.insert(0, "AP %s" % args.mac)
    if args.label:
        label_bits.append(args.label)
    return freq_mhz, " ".join(label_bits)
