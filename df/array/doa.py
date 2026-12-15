"""4-antenna array: covariance -> MUSIC / Capon / Bartlett spectrum -> bearing + confidence."""
import math

import numpy as np

from df.array.geometry import az_grid, steering


# ------------------------------------------------------------------------------------------- direction finding
def covariance(S):
    S = np.asarray(S, np.complex128)
    R = S @ S.conj().T / max(1, S.shape[1])
    return (R + R.conj().T) / 2



def spectrum(R, pos, lam, az, method="music", nsrc=1):
    """Direction spectrum (linear, max 1) over az for covariance R."""
    A = steering(pos, az, lam)                                # [4, n]
    M = R.shape[0]
    if method == "capon":
        load = 1e-3 * np.real(np.trace(R)) / M
        Ri = np.linalg.inv(R + load * np.eye(M))
        p = 1.0 / np.maximum(np.real(np.einsum("in,ij,jn->n", A.conj(), Ri, A)), 1e-30)
    elif method == "bartlett":
        p = np.real(np.einsum("in,ij,jn->n", A.conj(), R, A))
    else:
        w, v = np.linalg.eigh(R)
        En = v[:, :M - nsrc]                                  # noise subspace (smallest eigenvalues)
        p = 1.0 / np.maximum(np.sum(np.abs(En.conj().T @ A) ** 2, axis=0), 1e-30)
    return p / (np.max(p) + 1e-30)



def _peaks(az, p, circular):
    n = len(p)
    out = []
    for i in range(n):
        a, b = (i - 1) % n, (i + 1) % n
        if not circular and (i == 0 or i == n - 1):
            nb = [p[i + 1]] if i == 0 else [p[i - 1]]
            if all(p[i] >= q for q in nb):
                out.append(i)
            continue
        if p[i] >= p[a] and p[i] > p[b]:
            out.append(i)
    return sorted(out, key=lambda i: -p[i])



def bearing(R, pos, lam, geom="square", method="music", nsrc=1, step=0.5):
    """Bearing from a 4x4 covariance -> dict(bearing, confidence 0..1, second-best peak, its level in dB, eigen
    ratio, coarse spectrum in 5-degree steps for a polar plot)."""
    az = az_grid(geom, step)
    p = spectrum(R, pos, lam, az, method, nsrc)
    pk = _peaks(az, p, geom != "line")
    i0 = pk[0] if pk else int(np.argmax(p))
    # refine the top peak with a parabola through its neighbours
    n = len(p)
    a, b = (i0 - 1) % n, (i0 + 1) % n
    den = p[a] - 2 * p[i0] + p[b]
    off = 0.5 * (p[a] - p[b]) / den if den < 0 else 0.0
    br = float(az[i0] + max(-0.5, min(0.5, off)) * step)
    if geom != "line":
        br %= 360.0
    w = np.linalg.eigvalsh(R)
    eig = float(w[-1] / (np.sum(w) + 1e-30))                # 1 = one clean source, 0.25 = noise only
    second = float(az[pk[1]]) if len(pk) > 1 else None
    second_db = float(10 * math.log10(p[pk[1]] + 1e-12)) if len(pk) > 1 else None
    sharp = 1.0 - (float(np.median(p)) if len(p) else 1.0)
    conf = max(0.0, min(1.0, (eig - 0.25) / 0.75)) * (sharp if method != "bartlett" else 1.0)
    coarse_az = np.arange(0, 360, 5.0) if geom != "line" else np.arange(-90, 91, 5.0)
    coarse = spectrum(R, pos, lam, coarse_az, method, nsrc)
    return {"bearing": br, "confidence": conf, "eig": eig, "second": second, "second_db": second_db,
            "spectrum_az": coarse_az.tolist(), "spectrum_db": [round(10 * math.log10(v + 1e-6), 1) for v in coarse],
            "method": method}
