"""4-antenna array: antenna positions, direction grid, plane-wave response, spacing checks."""
import numpy as np


CH_NAMES = ["B-RX1", "B-RX2", "C-RX1", "C-RX2"]



# ------------------------------------------------------------------------------------------------------ geometry
def positions(geom, spacing_m, custom=None):
    """Antenna positions [4, 2] in metres (x = right, y = front), in array channel order B-RX1, B-RX2, C-RX1, C-RX2.
    square: B-RX1 front-left, B-RX2 front-right, C-RX1 back-right, C-RX2 back-left (clockwise seen from above),
            spacing = side of the square.
    line:   all four in a row left to right, spacing between neighbours.
    custom: "x1,y1;x2,y2;x3,y3;x4,y4" in metres."""
    d = float(spacing_m)
    if geom == "square":
        return np.array([[-d / 2, d / 2], [d / 2, d / 2], [d / 2, -d / 2], [-d / 2, -d / 2]])
    if geom == "line":
        return np.array([[(k - 1.5) * d, 0.0] for k in range(4)])
    if geom == "custom":
        pts = [[float(v) for v in p.split(",")] for p in (custom or "").split(";") if p.strip()]
        if len(pts) != 4 or any(len(p) != 2 for p in pts):
            raise ValueError("--positions needs 4 points: x1,y1;x2,y2;x3,y3;x4,y4 (metres)")
        return np.array(pts)
    raise ValueError("unknown geometry %r" % geom)



def az_grid(geom, step=0.5):
    if geom == "line":
        return np.arange(-90.0, 90.0 + step / 2, step)
    return np.arange(0.0, 360.0, step)



def steering(pos, az_deg, lam):
    """Plane-wave response [4, n] of the array to directions az_deg (0 = front, clockwise). The sign matches the
    2-antenna DF: a signal from the side of an antenna reaches it first, which advances its phase."""
    az = np.radians(np.atleast_1d(az_deg))
    u = np.stack([np.sin(az), np.cos(az)])                   # [2, n]
    return np.exp(2j * np.pi * (pos @ u) / lam)



def spacing_warning(geom, pos, lam):
    """Text if the antennas are too far apart to be unambiguous at this wavelength (else None)."""
    gaps = [np.linalg.norm(pos[i] - pos[j]) for i in range(4) for j in range(i + 1, 4)]
    near = min(gaps)
    lim = lam / 2 if geom == "line" else lam / 2 * 1.05
    if near > lim:
        return ("antennas %.0f mm apart is more than half a wavelength (%.0f mm) - bearings can come out on a wrong "
                "angle. Move them closer." % (near * 1000, lam / 2 * 1000))
    if near < lam / 12:
        return ("antennas only %.0f mm apart (a twelfth of a wavelength at this frequency is %.0f mm) - bearings "
                "will be wide and noisy. Use the bigger array for this band." % (near * 1000, lam / 12 * 1000))
    return None
