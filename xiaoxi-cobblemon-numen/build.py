import os
import sys
import glob
import shutil
import zipfile
import tempfile
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"
RES_DIR = ROOT / "resources"
BUILD_DIR = ROOT / "build"
CLASSES_DIR = BUILD_DIR / "classes"
OUT_JAR = BUILD_DIR / "xiaoxi-cobblemon-numen-2.2.0.jar"

JDK_BIN = Path(os.environ.get("JAVA_HOME", "")) / "bin" if os.environ.get("JAVA_HOME") else Path("java").parent
JAVAC = JDK_BIN / "javac.exe"
JAR_EXE = JDK_BIN / "jar.exe"

MC_ROOT = Path(r"D:\mc\.minecraft")
MC_INST = MC_ROOT / r"versions\Lets go cobblemon master [6.0.2fix]"
MODS = MC_INST / "mods"


def collect_classpath(tmp_dir: Path) -> list[str]:
    cp: list[Path] = []
    # 1. Remapped MC 1.21.1 intermediary JAR
    mc_jar = MC_INST / ".fabric" / "remappedJars" / "minecraft-1.21.1-0.19.1" / "client-intermediary.jar"
    assert mc_jar.exists(), f"Missing {mc_jar}"
    cp.append(mc_jar)

    # 2. Core libraries (fabric-loader, gson, slf4j, brigadier, datafixerupper, authlib, etc.)
    for pat in [
        "net/fabricmc/fabric-loader/0.19.1/fabric-loader-0.19.1.jar",
        "net/fabricmc/sponge-mixin/*/sponge-mixin-*.jar",
        "com/google/code/gson/gson/2.10.1/gson-2.10.1.jar",
        "org/slf4j/slf4j-api/2.0.9/slf4j-api-2.0.9.jar",
        "com/mojang/brigadier/1.3.10/brigadier-1.3.10.jar",
        "com/mojang/datafixerupper/*/datafixerupper-*.jar",
        "com/mojang/authlib/*/authlib-*.jar",
        "it/unimi/dsi/fastutil/*/fastutil-*.jar",
        "org/jetbrains/annotations/*/annotations-*.jar",
    ]:
        matches = sorted(glob.glob(str(MC_ROOT / "libraries" / pat)))
        if matches:
            cp.append(Path(matches[-1]))

    # 3. Cobblemon, Numen, Fabric API, Fabric Language Kotlin + their nested META-INF/jars/*.jar!
    mod_jars = [
        MODS / "[宝可梦-本体]Cobblemon-fabric-1.8.1+1.21.1.jar",
        MODS / "numen-fabric-1.21.1-0.1.4.1.jar",
        MODS / "fabric-api-0.116.17+1.21.1.jar",
        MODS / "[前置]fabric-language-kotlin-1.13.7+kotlin.2.2.21.jar",
    ]
    for mj in mod_jars:
        assert mj.exists(), f"Missing mod jar {mj}"
        cp.append(mj)
        with zipfile.ZipFile(mj) as z:
            for name in z.namelist():
                if name.startswith("META-INF/jars/") and name.endswith(".jar"):
                    extracted = Path(z.extract(name, tmp_dir / mj.stem))
                    cp.append(extracted)

    return [str(p) for p in cp]


def main():
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    CLASSES_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="xiaoxi_mc_cp_") as td:
        cp_list = collect_classpath(Path(td))
        java_files = [str(p) for p in sorted(SRC_DIR.rglob("*.java"))]
        print(f"Compiling {len(java_files)} Java files with Java 21 ({len(cp_list)} classpath entries)...")

        cmd = [
            str(JAVAC),
            "-J-Duser.language=en",
            "--release", "21",
            "-encoding", "UTF-8",
            "-parameters",
            "-proc:none",
            "-cp", ";".join(cp_list),
            "-d", str(CLASSES_DIR),
        ] + java_files
        proc = subprocess.run(cmd, capture_output=True)
        out = (proc.stdout or b"").decode("utf-8", errors="replace")
        err = (proc.stderr or b"").decode("utf-8", errors="replace")
        if out:
            print(out)
        if err:
            print(err)
        if proc.returncode != 0:
            sys.exit(proc.returncode)

    # Copy resources (fabric.mod.json)
    for res in RES_DIR.rglob("*"):
        if res.is_file():
            rel = res.relative_to(RES_DIR)
            dst = CLASSES_DIR / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(res, dst)

    # Package JAR
    subprocess.check_call([str(JAR_EXE), "cf", str(OUT_JAR), "-C", str(CLASSES_DIR), "."])
    print(f"SUCCESS! Built {OUT_JAR} ({OUT_JAR.stat().st_size:,} bytes)")

    with zipfile.ZipFile(OUT_JAR) as z:
        print("JAR contents:")
        for n in sorted(z.namelist()):
            print(" ", n)


if __name__ == "__main__":
    main()
