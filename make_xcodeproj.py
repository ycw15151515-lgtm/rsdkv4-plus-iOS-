#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Rsdkv4 plus iOS.xcodeproj 생성기  (RSDKv4 / RSDKv4+ 디컴파일 -> iOS 앱 타깃)

레포 루트(RSDKv4/ 와 dependencies/ 가 있는 폴더)에서 실행하세요:

    python3 make_xcodeproj.py

실제 파일을 스캔해서 프로젝트를 만들기 때문에, 소스를 추가/삭제했다면 다시 실행하면 됩니다.

옵션
  root             레포 경로 (기본: 현재 폴더)
  --no-plus        Plus DLC 끄기 (RSDK_AUTOBUILD=1). 빌드를 다른 사람에게 배포할 때는 라이선스상 필수
  --bundle-id ID   번들 ID (기본 com.decomp.rsdkv4plus)
  --team TEAMID    Apple 개발자 팀 ID (Signing 자동 설정)
  --min-ios VER    최소 iOS 버전 (기본 13.0)
  --name NAME      프로젝트 이름 (기본 "Rsdkv4 plus iOS")
"""
import argparse
import hashlib
import html
import os
import re
import sys
from pathlib import Path

# ------------------------------------------------------------------ 설정
TARGET_NAME = "RSDKv4Plus"
DISPLAY_NAME = "RSDKv4+"
SOURCE_DIR = "RSDKv4"
IOS_DEP_DIRS = ["dependencies/ios", "dependencies/iOS"]

# iOS에서 컴파일하지 않을 소스 (정규식, 레포 기준 상대경로에 매칭)
EXCLUDE_SOURCE = [
    r"(?i)(steam|discord|curl)[^/]*$",  # Steam / Discord RPC / cURL
    r"(?i)(^|/)(uwp|windows|win32|android|switch|vita|3ds|xbox|ps3|wp7)/",  # 다른 플랫폼 전용 폴더
]

# CMake 플래그 -> 매크로 (기본값 기준, README 참고). Plus 여부는 아래에서 따로 처리
BASE_DEFINES = [
    "RSDK_REVISION=3",
    "FORCE_CASE_INSENSITIVE=0",
    "RETRO_USE_MOD_LOADER=1",
    "RETRO_USE_NETWORKING=1",
    "RETRO_USING_OPENGL=1",
    "RETRO_USE_ORIGINAL_CODE=0",
    "RETRO_USE_SDL2=1",
    "GLES_SILENCE_DEPRECATION=1",
]
# RSDKv4+ 전용 옵션(Steam/Discord/cURL/업데이트 체커)은 iOS에서 안 쓰므로 일부러 define 하지 않습니다.

SYSTEM_FRAMEWORKS = [
    "UIKit", "Foundation", "QuartzCore", "OpenGLES", "AVFoundation", "AudioToolbox",
    "CoreAudio", "CoreGraphics", "CoreMotion", "CoreHaptics", "GameController", "Metal",
]
KNOWN_HEADERS = ["tinyxml2.h", "theoraplay.h", "stb_image.h", "asio.hpp"]
NEEDED_FRAMEWORKS = [("SDL2", True), ("Ogg", True), ("Vorbis", True), ("Theora", False)]

SRC_TYPES = {
    ".c": "sourcecode.c.c", ".cpp": "sourcecode.cpp.cpp", ".cc": "sourcecode.cpp.cpp",
    ".cxx": "sourcecode.cpp.cpp", ".m": "sourcecode.c.objc", ".mm": "sourcecode.cpp.objcpp",
}
HDR_TYPES = {".h": "sourcecode.c.h", ".hpp": "sourcecode.cpp.h", ".hh": "sourcecode.cpp.h"}
BUNDLE_EXT = {".framework", ".xcframework", ".xcassets"}
SKIP_DIRS = {".git", "build", "DerivedData", "__pycache__", "node_modules"}


# ------------------------------------------------------------------ 유틸
def walk(base):
    """파일을 순회. .framework/.xcframework/.xcassets 는 폴더지만 파일처럼 취급(내부로 안 들어감)."""
    stack = [Path(base)]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for e in entries:
            if e.name.startswith(".") or e.name in SKIP_DIRS:
                continue
            if e.is_dir():
                if e.suffix in BUNDLE_EXT:
                    yield e
                elif not e.is_symlink():
                    stack.append(e)
            else:
                yield e


def uid(*parts):
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:24].upper()


_SAFE = re.compile(r"^[A-Za-z0-9_./]+$")


def q(s):
    s = str(s)
    if s and _SAFE.match(s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def ser(v, depth=0, inline=False):
    if isinstance(v, dict):
        if inline:
            return "{" + "".join("%s = %s; " % (q(k), ser(x, 0, True)) for k, x in v.items()) + "}"
        pad = "\t" * (depth + 1)
        out = "{\n"
        for k, x in v.items():
            out += "%s%s = %s;\n" % (pad, q(k), ser(x, depth + 1))
        return out + "\t" * depth + "}"
    if isinstance(v, (list, tuple)):
        if inline:
            return "(" + "".join("%s, " % ser(x, 0, True) for x in v) + ")"
        pad = "\t" * (depth + 1)
        out = "(\n"
        for x in v:
            out += "%s%s,\n" % (pad, ser(x, depth + 1))
        return out + "\t" * depth + ")"
    return q(v)


def is_static_framework(fw):
    """프레임워크 바이너리가 정적 라이브러리(ar)인지 확인 -> 정적이면 앱에 임베드하면 안 됨."""
    exe = fw / fw.stem
    try:
        with open(str(exe), "rb") as f:
            head = f.read(8)
            if head == b"!<arch>\n":
                return True
            if head[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
                is64 = head[:4] == b"\xca\xfe\xba\xbf"
                n = int.from_bytes(head[4:8], "big")
                size = 32 if is64 else 20
                for i in range(min(n, 8)):
                    f.seek(8 + i * size)
                    e = f.read(size)
                    off = int.from_bytes(e[8:16] if is64 else e[8:12], "big")
                    f.seek(off)
                    if f.read(8) == b"!<arch>\n":
                        return True
    except OSError:
        pass
    return False


# ------------------------------------------------------------------ 메인
def main():
    ap = argparse.ArgumentParser(description="Rsdkv4 plus iOS.xcodeproj 생성기")
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--name", default="Rsdkv4 plus iOS")
    ap.add_argument("--bundle-id", default="com.decomp.rsdkv4plus")
    ap.add_argument("--team", default="")
    ap.add_argument("--min-ios", default="13.0")
    ap.add_argument("--no-plus", action="store_true")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    src_root = root / SOURCE_DIR
    if not src_root.is_dir():
        sys.exit("오류: '%s' 폴더를 찾을 수 없어요. 레포 루트에서 실행하거나 경로를 인자로 넘겨주세요." % SOURCE_DIR)

    def rel(p):
        return Path(p).relative_to(root).as_posix()

    warnings, notes = [], []

    # ---- 1) RSDKv4/ 소스 스캔
    sources, headers, excluded = [], [], []
    for p in walk(src_root):
        ext, r = p.suffix.lower(), rel(p)
        if ext in SRC_TYPES:
            if any(re.search(rx, r) for rx in EXCLUDE_SOURCE):
                excluded.append(r)
            else:
                sources.append(r)
        elif ext in HDR_TYPES:
            headers.append(r)

    # ---- 2) "#include 'xxx.cpp'" 로 묶는 유니티 파일 감지 -> 포함된 파일은 개별 컴파일 제외(중복 심볼 방지)
    inc_re = re.compile(r'^\s*#\s*include\s+"([^"]+\.(?:cpp|cc|cxx|c))"', re.M)
    members, unity = set(), []
    for r in sources:
        if not r.lower().endswith((".cpp", ".cc", ".cxx")):
            continue
        try:
            txt = (root / r).read_text(encoding="utf-8", errors="ignore")[:200000]
        except OSError:
            continue
        inc = inc_re.findall(txt)
        if len(inc) >= 3:
            unity.append(r)
            base = (root / r).parent
            for name in inc:
                for cand in (base / name, src_root / name):
                    cand = Path(os.path.normpath(str(cand)))
                    if cand.exists():
                        members.add(rel(cand))
                        break
    if unity:
        sources = [s for s in sources if s not in members]
        notes.append("유니티 빌드 파일 감지: %s (여기에 #include 된 %d개 파일은 개별 컴파일에서 제외)" % (", ".join(unity), len(members)))

    # ---- 3) dependencies/ 에서 추가 소스/헤더 폴더 찾기
    deps_dir = root / "dependencies"
    dep_files = list(walk(deps_dir)) if deps_dir.is_dir() else []

    def find_dep(name, prefer=()):
        hits = [p for p in dep_files if p.name == name]
        if not hits:
            return None

        def score(p):
            r = rel(p)
            for i, key in enumerate(prefer):
                if key in r:
                    return (i, len(r))
            return (len(prefer), len(r))
        return min(hits, key=score)

    have_names = {Path(s).name for s in sources}
    extra_sources, include_dirs = [], []
    for name, prefer, label in [
        ("tinyxml2.cpp", ("/all/",), "tinyxml2 (모드 로더)"),
        ("theoraplay.c", ("/all/",), "theoraplay (영상 재생, RSDKv4+)"),
        ("cocoaHelpers.mm", ("dependencies/ios", "dependencies/mac"), "cocoaHelpers.mm (Apple 경로 도우미)"),
    ]:
        if name in have_names:
            continue
        p = find_dep(name, prefer)
        if p:
            extra_sources.append(rel(p))
            include_dirs.append(rel(p.parent))
            for h in sorted(p.parent.glob("*")):
                if h.suffix.lower() in HDR_TYPES and rel(h) not in headers:
                    headers.append(rel(h))
        else:
            warnings.append("%s 을(를) dependencies/ 에서 못 찾았어요 (이 레포에 없는 기능이면 무시)" % label)
    for h in KNOWN_HEADERS:
        p = find_dep(h, ("/all/",))
        if p:
            include_dirs.append(rel(p.parent))
    seen = set()
    include_dirs = [d for d in include_dirs if not (d in seen or seen.add(d))]

    # ---- 4) dependencies/ios : 프레임워크, 정적 라이브러리, 리소스
    ios_dir = next((root / d for d in IOS_DEP_DIRS if (root / d).is_dir()), None)
    frameworks, libs, resources = [], [], []
    if ios_dir is None:
        warnings.append("dependencies/ios 폴더가 없어요 -> SDL2/Ogg/Vorbis 프레임워크를 넣고 다시 실행하세요.")
    else:
        names = set()
        for p in walk(ios_dir):
            ext = p.suffix.lower()
            if ext in (".framework", ".xcframework"):
                if p.name in names:
                    warnings.append("같은 이름의 프레임워크가 여러 개예요, 첫 번째만 사용: %s" % rel(p))
                    continue
                names.add(p.name)
                frameworks.append(p)
            elif ext == ".a":
                libs.append(p)
            elif ext in (".xcassets", ".storyboard", ".rsdk") or p.name == "Default.png":
                resources.append(p)
        stems = {f.stem.lower() for f in frameworks}
        for need, required in NEEDED_FRAMEWORKS:
            if need.lower() not in stems:
                warnings.append("%s 프레임워크를 dependencies/ios 에서 못 찾았어요%s" % (
                    need, "" if required else " (영상 재생용, RSDKv4+만 필요)"))
        if not any(r.suffix == ".rsdk" for r in resources):
            notes.append("Data.rsdk 가 dependencies/ios 에 없어서 번들에 포함하지 않았어요 (앱 Documents 폴더에 넣어도 됩니다).")

    # ---- 5) 객체 생성
    objs = {}

    def add(id_, isa, props, inline=False):
        assert id_ not in objs, "ID 충돌: " + id_
        d = {"isa": isa}
        d.update(props)
        objs[id_] = (isa, d, inline)
        return id_

    tree = {}

    def tree_add(path, fid):
        parts = path.split("/")
        node = tree
        for d in parts[:-1]:
            node = node.setdefault(d, {})
        node[parts[-1]] = fid

    refs = {}

    def file_ref(path, ftype):
        if path in refs:
            return refs[path]
        fid = uid("ref", path)
        props = {}
        if ftype.startswith("sourcecode"):
            props["fileEncoding"] = "4"
        props["lastKnownFileType"] = ftype
        props["path"] = path.rsplit("/", 1)[-1]
        props["sourceTree"] = "<group>"
        add(fid, "PBXFileReference", props, True)
        tree_add(path, fid)
        refs[path] = fid
        return fid

    def build_file(phase, key, ref_id, settings=None):
        bid = uid("bf", phase, key)
        props = {"fileRef": ref_id}
        if settings:
            props["settings"] = settings
        return add(bid, "PBXBuildFile", props, True)

    src_builds, fw_builds, res_builds, emb_builds = [], [], [], []

    for r in sorted(sources + extra_sources, key=str.lower):
        src_builds.append(build_file("src", r, file_ref(r, SRC_TYPES[Path(r).suffix.lower()])))
    for r in sorted(headers, key=str.lower):
        file_ref(r, HDR_TYPES[Path(r).suffix.lower()])

    fw_dirs, lib_dirs = [], []
    for p in frameworks:
        r = rel(p)
        is_x = p.suffix.lower() == ".xcframework"
        fid = file_ref(r, "wrapper.xcframework" if is_x else "wrapper.framework")
        fw_builds.append(build_file("fw", r, fid))
        if not is_x and is_static_framework(p):
            notes.append("%s 는 정적 프레임워크라 링크만 하고 앱에 임베드하지 않았어요." % p.name)
        else:
            emb_builds.append(build_file("emb", r, fid, {"ATTRIBUTES": ["CodeSignOnCopy", "RemoveHeadersOnCopy"]}))
        d = rel(p.parent)
        if d not in fw_dirs:
            fw_dirs.append(d)
    for p in libs:
        r = rel(p)
        fw_builds.append(build_file("fw", r, file_ref(r, "archive.ar")))
        d = rel(p.parent)
        if d not in lib_dirs:
            lib_dirs.append(d)

    appicon, launch = None, None
    for p in resources:
        r = rel(p)
        ext = p.suffix.lower()
        if ext == ".xcassets":
            ftype = "folder.assetcatalog"
            icons = sorted(p.glob("*.appiconset"))
            if icons:
                appicon = "AppIcon" if any(i.stem == "AppIcon" for i in icons) else icons[0].stem
        elif ext == ".storyboard":
            ftype = "file.storyboard"
            if launch is None or p.stem == "LaunchScreen":
                launch = p.stem
        elif ext == ".png":
            ftype = "image.png"
        else:
            ftype = "file"
        res_builds.append(build_file("res", r, file_ref(r, ftype)))

    # 시스템 프레임워크
    sys_children = []
    for n in SYSTEM_FRAMEWORKS:
        fid = uid("sysfw", n)
        add(fid, "PBXFileReference", {
            "lastKnownFileType": "wrapper.framework", "name": n + ".framework",
            "path": "System/Library/Frameworks/%s.framework" % n, "sourceTree": "SDKROOT"}, True)
        sys_children.append(fid)
        fw_builds.append(build_file("fw", "sys:" + n, fid))
    G_FW = uid("group", "@Frameworks")
    add(G_FW, "PBXGroup", {"children": sys_children, "name": "Frameworks", "sourceTree": "<group>"})

    # 제품
    PRODUCT = uid("product")
    add(PRODUCT, "PBXFileReference", {"explicitFileType": "wrapper.application", "includeInIndex": "0",
                                      "path": TARGET_NAME + ".app", "sourceTree": "BUILT_PRODUCTS_DIR"}, True)
    G_PROD = uid("group", "@Products")
    add(G_PROD, "PBXGroup", {"children": [PRODUCT], "name": "Products", "sourceTree": "<group>"})

    # 폴더 구조 그룹
    def emit_group(name, node, path):
        children = []
        for k in sorted(node, key=lambda s: (not isinstance(node[s], dict), s.lower())):
            v = node[k]
            children.append(emit_group(k, v, path + "/" + k) if isinstance(v, dict) else v)
        gid = uid("group", path)
        add(gid, "PBXGroup", {"children": children, "path": name, "sourceTree": "<group>"})
        return gid

    top = []
    for k in sorted(tree, key=lambda s: (not isinstance(tree[s], dict), s.lower())):
        v = tree[k]
        top.append(emit_group(k, v, k) if isinstance(v, dict) else v)
    G_MAIN = uid("group", "@Main")
    add(G_MAIN, "PBXGroup", {"children": top + [G_FW, G_PROD], "sourceTree": "<group>"})

    # 빌드 페이즈
    P_SRC, P_FW, P_RES, P_EMB = uid("phase", "src"), uid("phase", "fw"), uid("phase", "res"), uid("phase", "emb")
    mask = "2147483647"
    add(P_SRC, "PBXSourcesBuildPhase", {"buildActionMask": mask, "files": src_builds, "runOnlyForDeploymentPostprocessing": "0"})
    add(P_FW, "PBXFrameworksBuildPhase", {"buildActionMask": mask, "files": fw_builds, "runOnlyForDeploymentPostprocessing": "0"})
    add(P_RES, "PBXResourcesBuildPhase", {"buildActionMask": mask, "files": res_builds, "runOnlyForDeploymentPostprocessing": "0"})
    add(P_EMB, "PBXCopyFilesBuildPhase", {"buildActionMask": mask, "dstPath": "", "dstSubfolderSpec": "10",
                                          "files": emb_builds, "name": "Embed Frameworks",
                                          "runOnlyForDeploymentPostprocessing": "0"})

    # 빌드 설정
    plus_define = "RSDK_AUTOBUILD=%d" % (1 if args.no_plus else 0)
    proj_common = {
        "ALWAYS_SEARCH_USER_PATHS": "NO",
        "CLANG_CXX_LANGUAGE_STANDARD": "gnu++17",
        "CLANG_CXX_LIBRARY": "libc++",
        "CLANG_ENABLE_MODULES": "NO",
        "CLANG_ENABLE_OBJC_ARC": "YES",
        "COPY_PHASE_STRIP": "NO",
        "ENABLE_STRICT_OBJC_MSGSEND": "YES",
        "GCC_C_LANGUAGE_STANDARD": "gnu11",
        "GCC_NO_COMMON_BLOCKS": "YES",
        "IPHONEOS_DEPLOYMENT_TARGET": args.min_ios,
        "SDKROOT": "iphoneos",
        "TARGETED_DEVICE_FAMILY": "1,2",
    }
    proj_debug = dict(proj_common)
    proj_debug.update({
        "DEBUG_INFORMATION_FORMAT": "dwarf",
        "ENABLE_TESTABILITY": "YES",
        "GCC_DYNAMIC_NO_PIC": "NO",
        "GCC_OPTIMIZATION_LEVEL": "0",
        "GCC_PREPROCESSOR_DEFINITIONS": ["DEBUG=1", "$(inherited)"],
        "ONLY_ACTIVE_ARCH": "YES",
    })
    proj_release = dict(proj_common)
    proj_release.update({
        "DEBUG_INFORMATION_FORMAT": "dwarf-with-dsym",
        "ENABLE_NS_ASSERTIONS": "NO",
        "GCC_OPTIMIZATION_LEVEL": "3",
        "VALIDATE_PRODUCT": "YES",
    })

    hdr_paths = ["$(inherited)", "$(SRCROOT)", "$(SRCROOT)/" + SOURCE_DIR] + ["$(SRCROOT)/" + d for d in include_dirs]
    tgt = {
        "ASSETCATALOG_COMPILER_APPICON_NAME": appicon,
        "CODE_SIGN_STYLE": "Automatic",
        "CURRENT_PROJECT_VERSION": "1",
        "DEVELOPMENT_TEAM": args.team or None,
        "FRAMEWORK_SEARCH_PATHS": ["$(inherited)"] + ["$(SRCROOT)/" + d for d in fw_dirs],
        "GCC_PREPROCESSOR_DEFINITIONS": ["$(inherited)", plus_define] + BASE_DEFINES,
        "GENERATE_INFOPLIST_FILE": "YES",
        "HEADER_SEARCH_PATHS": hdr_paths,
        "INFOPLIST_KEY_CFBundleDisplayName": DISPLAY_NAME,
        "INFOPLIST_KEY_LSSupportsOpeningDocumentsInPlace": "YES",
        "INFOPLIST_KEY_UIFileSharingEnabled": "YES",
        "INFOPLIST_KEY_UILaunchStoryboardName": launch,
        "INFOPLIST_KEY_UIRequiresFullScreen": "YES",
        "INFOPLIST_KEY_UIStatusBarHidden": "YES",
        "INFOPLIST_KEY_UISupportedInterfaceOrientations": "UIInterfaceOrientationLandscapeLeft UIInterfaceOrientationLandscapeRight",
        "INFOPLIST_KEY_UISupportedInterfaceOrientations_iPad": "UIInterfaceOrientationLandscapeLeft UIInterfaceOrientationLandscapeRight",
        "LD_RUNPATH_SEARCH_PATHS": ["$(inherited)", "@executable_path/Frameworks"],
        "LIBRARY_SEARCH_PATHS": (["$(inherited)"] + ["$(SRCROOT)/" + d for d in lib_dirs]) if lib_dirs else None,
        "MARKETING_VERSION": "1.0",
        "PRODUCT_BUNDLE_IDENTIFIER": args.bundle_id,
        "PRODUCT_NAME": "$(TARGET_NAME)",
    }
    tgt = {k: v for k, v in tgt.items() if v is not None}

    C_PD, C_PR, C_TD, C_TR = uid("cfg", "pd"), uid("cfg", "pr"), uid("cfg", "td"), uid("cfg", "tr")
    add(C_PD, "XCBuildConfiguration", {"buildSettings": proj_debug, "name": "Debug"})
    add(C_PR, "XCBuildConfiguration", {"buildSettings": proj_release, "name": "Release"})
    add(C_TD, "XCBuildConfiguration", {"buildSettings": tgt, "name": "Debug"})
    add(C_TR, "XCBuildConfiguration", {"buildSettings": tgt, "name": "Release"})
    CL_P, CL_T = uid("cl", "project"), uid("cl", "target")
    add(CL_P, "XCConfigurationList", {"buildConfigurations": [C_PD, C_PR], "defaultConfigurationIsVisible": "0", "defaultConfigurationName": "Release"})
    add(CL_T, "XCConfigurationList", {"buildConfigurations": [C_TD, C_TR], "defaultConfigurationIsVisible": "0", "defaultConfigurationName": "Release"})

    TARGET, PROJECT = uid("target"), uid("project")
    add(TARGET, "PBXNativeTarget", {
        "buildConfigurationList": CL_T,
        "buildPhases": [P_SRC, P_FW, P_RES, P_EMB],
        "buildRules": [],
        "dependencies": [],
        "name": TARGET_NAME,
        "productName": TARGET_NAME,
        "productReference": PRODUCT,
        "productType": "com.apple.product-type.application",
    })
    add(PROJECT, "PBXProject", {
        "attributes": {
            "BuildIndependentTargetsInParallel": "1",
            "LastUpgradeCheck": "1600",
            "TargetAttributes": {TARGET: {"CreatedOnToolsVersion": "14.0"}},
        },
        "buildConfigurationList": CL_P,
        "compatibilityVersion": "Xcode 14.0",
        "developmentRegion": "en",
        "hasScannedForEncodings": "0",
        "knownRegions": ["en", "Base"],
        "mainGroup": G_MAIN,
        "productRefGroup": G_PROD,
        "projectDirPath": "",
        "projectRoot": "",
        "targets": [TARGET],
    })

    # ---- 6) 파일 쓰기
    order = ["PBXBuildFile", "PBXCopyFilesBuildPhase", "PBXFileReference", "PBXFrameworksBuildPhase", "PBXGroup",
             "PBXNativeTarget", "PBXProject", "PBXResourcesBuildPhase", "PBXSourcesBuildPhase",
             "XCBuildConfiguration", "XCConfigurationList"]
    out = ["// !$*UTF8*$!", "{", "\tarchiveVersion = 1;", "\tclasses = {", "\t};", "\tobjectVersion = 56;", "\tobjects = {", ""]
    for isa in order:
        items = sorted([(i, d, inl) for i, (s, d, inl) in objs.items() if s == isa], key=lambda t: t[0])
        if not items:
            continue
        out.append("/* Begin %s section */" % isa)
        for i, d, inl in items:
            out.append("\t\t%s = %s;" % (i, ser(d, 2, inl)))
        out.append("/* End %s section */" % isa)
        out.append("")
    out += ["\t};", "\trootObject = %s;" % PROJECT, "}", ""]

    proj_dir = root / (args.name + ".xcodeproj")
    (proj_dir / "xcshareddata" / "xcschemes").mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.xcworkspace").mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.pbxproj").write_text("\n".join(out), encoding="utf-8")
    (proj_dir / "project.xcworkspace" / "contents.xcworkspacedata").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<Workspace\n   version = "1.0">\n   <FileRef\n      location = "self:">\n   </FileRef>\n</Workspace>\n',
        encoding="utf-8")

    container = html.escape("container:" + args.name + ".xcodeproj", quote=True)
    bref = ('<BuildableReference\n            BuildableIdentifier = "primary"\n            BlueprintIdentifier = "%s"\n'
            '            BuildableName = "%s.app"\n            BlueprintName = "%s"\n'
            '            ReferencedContainer = "%s">\n         </BuildableReference>') % (TARGET, TARGET_NAME, TARGET_NAME, container)
    scheme = '''<?xml version="1.0" encoding="UTF-8"?>
<Scheme
   LastUpgradeVersion = "1600"
   version = "1.7">
   <BuildAction
      parallelizeBuildables = "YES"
      buildImplicitDependencies = "YES">
      <BuildActionEntries>
         <BuildActionEntry
            buildForTesting = "YES"
            buildForRunning = "YES"
            buildForProfiling = "YES"
            buildForArchiving = "YES"
            buildForAnalyzing = "YES">
         %(b)s
         </BuildActionEntry>
      </BuildActionEntries>
   </BuildAction>
   <TestAction
      buildConfiguration = "Debug"
      selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB"
      selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB"
      shouldUseLaunchSchemeArgsEnv = "YES">
      <Testables>
      </Testables>
   </TestAction>
   <LaunchAction
      buildConfiguration = "Debug"
      selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB"
      selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB"
      launchStyle = "0"
      useCustomWorkingDirectory = "NO"
      ignoresPersistentStateOnLaunch = "NO"
      debugDocumentVersioning = "YES"
      debugServiceExtension = "internal"
      allowLocationSimulation = "YES">
      <BuildableProductRunnable
         runnableDebuggingMode = "0">
         %(b)s
      </BuildableProductRunnable>
   </LaunchAction>
   <ProfileAction
      buildConfiguration = "Release"
      shouldUseLaunchSchemeArgsEnv = "YES"
      savedToolIdentifier = ""
      useCustomWorkingDirectory = "NO"
      debugDocumentVersioning = "YES">
      <BuildableProductRunnable
         runnableDebuggingMode = "0">
         %(b)s
      </BuildableProductRunnable>
   </ProfileAction>
   <AnalyzeAction
      buildConfiguration = "Debug">
   </AnalyzeAction>
   <ArchiveAction
      buildConfiguration = "Release"
      revealArchiveInOrganizer = "YES">
   </ArchiveAction>
</Scheme>
''' % {"b": bref}
    (proj_dir / "xcshareddata" / "xcschemes" / (TARGET_NAME + ".xcscheme")).write_text(scheme, encoding="utf-8")

    # ---- 7) 리포트
    print("만들었어요: %s" % proj_dir)
    print("  소스 %d개 (+ 의존성 %d개), 헤더 %d개" % (len(sources), len(extra_sources), len(headers)))
    print("  프레임워크 %d개 / 정적 라이브러리 %d개 / 리소스 %d개" % (len(frameworks), len(libs), len(resources)))
    print("  Plus DLC: %s  (%s)" % ("꺼짐" if args.no_plus else "켜짐", plus_define))
    if excluded:
        print("  iOS에서 제외한 소스 %d개:" % len(excluded))
        for e in excluded:
            print("    - " + e)
    for n in notes:
        print("  참고: " + n)
    for w in warnings:
        print("  주의: " + w)
    print("다음: Xcode로 열고 Signing & Capabilities 에서 Team을 선택한 뒤 실행하세요.")


if __name__ == "__main__":
    main()
