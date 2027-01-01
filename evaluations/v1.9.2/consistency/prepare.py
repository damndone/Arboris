"""Create only the synthetic inputs needed by the paired offline references."""
import hashlib
from pathlib import Path
import shutil
import sys

import numpy as np
import pandas as pd
from scipy.stats import norm


def write(root, name, df, filename="sample.csv"):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    df.to_csv(folder / filename, index=False, mode="x")


def sampling(root):
    i = np.arange(160)
    h, g, x = i // 80, i // 20, i % 20 - 9
    effects = np.array([-.7, .8, .45, -.55, -.2, .1, -.45, .45])[g]
    sample = pd.DataFrame(dict(idx=i, x=x, y=1+.6*x+effects*x+(i%3-1), wt=1, h=h, unit=g,
                               stratum=np.where(h == 0, "East", "West"), psu=[f"Town{k}" for k in g]))
    nested = sample.assign(psu=[f"Town{k%4}" for k in g])
    key = sample.assign(stratum=np.where(h == 0, "East", "East||North"),
                        psu=[("North||" if k < 4 else "")+f"Town{k%4}" for k in g])
    split = key.assign(psu=[("North||" if k == 0 else "")+f"Town{k%4}" for k in g])
    for label, df in dict(clean=sample, nest=nested, key=key, split=split).items():
        write(root, "clusters/"+label, df)
    original = pd.read_csv(root / "clusters/clean/sample.csv")
    for j in (0, 2, 4, 6, 8, 12):
        write(root, f"display/{j}", original.assign(y=original.y+original.x*(j/10-.6)))
    i = np.arange(120)
    x, part = i % 15 - 7, (i // 15) % 2
    write(root, "domain/integer", pd.DataFrame(dict(idx=i, parcel=2**53+part, eligible=part,
          psu=i//30*3+i%3, wt=1+i//30%2, x=x, y=2+x*np.where(part == 1, 3, -3)+x**2*.05+(i//30%3-1))))


def digits(root):
    i = np.arange(90)
    base = 2**53 + i % 3
    for form in ("plain", "dot", "scientific", "e0", "mix"):
        def token(k, value):
            s = str(value)
            if form == "scientific":
                return s[0]+"."+s[1:]+"e"+str(len(s)-1)
            if form == "dot" or form == "mix" and k == len(i)-1:
                return s+".0"
            return s + ("e0" if form == "e0" else "")
        write(root, f"inputs/{2**53}-{form}", pd.DataFrame(dict(idx=i, x=[token(*pair) for pair in enumerate(base)],
              y=np.array([0,10,3])[i%3]+i//3%3-1)))
    x1, noise, error, z = np.random.default_rng(273).normal(size=(4,300))
    xe = .7*z + .5*error + .3*noise
    for level, slope in zip((36,38,40), (2.1996555881115576,2.317348299306972,2.435041010502386)):
        write(root, f"extremes/{level}", pd.DataFrame(dict(x1=x1,xe=xe,z=z,y=2+.8*xe+noise+x1*slope)))


def likelihood(root):
    i = np.arange(300)
    x, k = i%5-2, i//5
    y = np.where(k < 20-7*x, "A", np.where(k < 40-6*x,"B","C"))
    for origin in (0,2000,10000,10**5,10**6,10**8,10**10):
        write(root, f"nominal/x{origin}", pd.DataFrame(dict(x=x+origin, y=y)))
    write(root, "nominal/small", pd.DataFrame(dict(x=x/10**8, y=y)))
    for n in (48,96,160):
        i = np.arange(n)
        g = 1*(i < n//2)
        events = pd.DataFrame(dict(time=1+i,event=1,group=g,x=(i*7)%11-5))
        write(root, f"cox/separation{n}", events.assign(x=g))
        write(root, f"cox/comparison{n}", events)
        write(root, f"cox/overlap{n}", events.assign(x=np.where((i == 1)|(i == n-2),1-g,g)))
    i = np.arange(48)
    for shift in (0,10**5,10**8,10**12):
        write(root, f"cox/origin{shift}", pd.DataFrame(dict(time=i%8+2, event=((i//8+i%8)%4 != 0).astype(int),
              group=i%5 < 2, x=(i%5-2)+3*(i >= 24)+shift)))


def quantiles(root):
    i = np.arange(105)
    x = i%21-10
    sample = pd.DataFrame(dict(x=x,y=3+2*x+(i//21-2)))
    for shift in (0,2000,10000,100000,1000000,10**8):
        write(root, f"qr/x{shift}", sample.assign(x=x+shift))
    write(root, "qr/constant", sample.assign(z=4))
    write(root, "qr/dependent", sample.assign(z=2*x))
    n = 201
    x = np.repeat([0,1], n)
    z = np.tile(norm.ppf((np.arange(n)+.5)/n),2)
    sample = pd.DataFrame(dict(x=x,y=3+.5*x+(1+.25*x)*z))
    write(root, "qr/joint", sample)
    write(root, "quantiles", sample, "binary.csv")
    draws = np.random.default_rng(20270101).integers(1,n+1,size=(499,n*2))
    draws[:,n:] += n
    np.savetxt(root/"qr/indices.csv", draws, delimiter=",", fmt="%d")
    x, z, eps = np.random.default_rng(711).standard_normal((3,377))
    write(root, "quantiles", pd.DataFrame(dict(x=x,z=z,y=2+.8*x-2*z+eps*(1+.3*np.abs(z)))), "continuous.csv")


def coordinates(root):
    for n in (64,120,253):
        z, x, noise, u = np.random.default_rng(1234).normal(size=(4,n))
        d = z + noise
        write(root, "iv-hac", pd.DataFrame(dict(y=2*d+.2*x+u, d=d, z=z, x=x)), f"sample{n}.csv")
    i = np.arange(1,61)
    cases = [("scale",1), ("x",10**12), ("x",2**55), ("y",10**12),
             ("scale",1e16), ("scale",10**14), ("x",10000), ("x",10**8)]
    for j, (axis, unit) in enumerate(cases):
        x = i*unit if axis == "scale" else i+unit if axis == "x" else i
        y = (unit if axis == "y" else 0)+5+2*i+((i-1)%3-1)*.3
        write(root, ("exports/" if j < 4 else "extra-exports/")+axis+str(unit),
              pd.DataFrame(dict(x=x, y=y)), "scale.csv")


def ranges(root):
    cases = [
        [-(2**63), -6, -3, 1, 2, 4, 8, 2**63-1],
        [0, 1, 2**63, 2**63+1, 2**64-2, 2**64-1],
        [0, 1, 2**60, 2**60+1],
        [-(2**60), -(2**60)+1, 0, 2**60],
        [0, 2**55, 2**63, 2**63+2**55],
        [-(2**63), -13, -2, 1, 1, 2**61, 2**62],
        [0, 1, 2**60],
        [-(2**63), 2**63-1],
    ]
    for k, values in enumerate(cases):
        write(root, "wide", pd.DataFrame({"x": list(map(str, reversed(values)))}), f"sample{k}.csv")


def preview(root):
    for i, (origin, n, suffix) in enumerate(((0, 90, ""), (2**53, 90, ".0"), (-2**55, 90, "e0"),
                                               (2**63+4, 90, ""), (2**55, 2, ""), (2**55, 1, ""))):
        samples = [str(origin+j%3)+suffix for j in range(n)] + [""]
        write(root, "preview", pd.DataFrame(dict(i=range(n+1), x=samples)), f"sample{i}.csv")
    for i, (origin, suffix) in enumerate(((2**55+1, ".0"), (-2**55-1, "e0"), (2**63+3, ""))):
        for j, n in enumerate((1, 3)):
            samples = [str(origin)+suffix]*n + [""]
            write(root, "preview", pd.DataFrame(dict(i=range(n+1), x=samples)), f"sample{6+2*i+j}.csv")


def prepare(dest):
    here = Path(__file__).resolve().parent
    base = (here.parents[2]/"local").resolve()
    dest = dest.resolve()
    if not dest.is_relative_to(base):
        raise ValueError("Choose a new directory in this checkout's local directory.")
    dest.mkdir(mode=0o700)
    for do in sorted(here.glob("*.do")):
        folder = dest/do.stem
        folder.mkdir()
        for source in (do, do.with_suffix(".R")):
            shutil.copyfile(source, folder/source.name)
    for build in (sampling, digits, likelihood, quantiles, coordinates, ranges, preview):
        build(dest)
    for path in sorted(dest.rglob("*")):
        if path.is_file():
            print(hashlib.sha256(path.read_bytes()).hexdigest(), path.relative_to(dest))


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
