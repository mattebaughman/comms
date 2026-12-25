"""Where things live. One 'home' folder is one separate team: its own store, hub and board."""
import hashlib, os, re, shlex, stat, unicodedata
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
CLI = PROJECT / "bin" / "comms"
TEAMS = (Path.home() / ".comms" / "teams").resolve()      # one team for each project, outside every project. The real path, because the hub and its socket are named after it


def home(path=None) -> Path:
    """The team to use: the one named with --home, else COMMS_HOME, else that of the project around the current folder."""
    x = path or os.environ.get("COMMS_HOME")
    return Path(x).expanduser().resolve() if x else team(project())


def team(p: Path) -> Path:
    """The home of a project's team. The name is for people, the number keeps two projects with the same name apart."""
    key = unicodedata.normalize("NFC", str(p)).casefold().removeprefix("/system/volumes/data")
    return TEAMS / f"{re.sub(r'[^a-z0-9_]+', '-', p.name.casefold()).strip('-')[:40] or 'root'}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def project(start=None) -> Path:
    """The project a folder belongs to: its git repository, else the nearest folder with an AGENTS.md or CLAUDE.md, else the nearest
    folder that has a team already, else the folder itself. Folders that only hold projects, such as the home folder, never count for what is in them."""
    here = Path(os.path.realpath(start or os.getcwd())); h = Path(os.path.realpath(Path.home()))
    shelves = {h, *h.parents, *(h / x for x in ("Desktop", "Documents", "Downloads")), Path("/"), Path("/tmp"), Path("/private/tmp"), Path("/Volumes")}
    up = [here, *(p for p in here.parents if p not in shelves)]
    for p in up:
        if r := repository(p): return p if r in shelves and r != here else r
    for found in (lambda p: any(os.path.isfile(p / x) for x in ("AGENTS.md", "CLAUDE.md")), lambda p: there(team(p) / "comms.db")):
        for p in up:
            if found(p): return p
    return here


def repository(p: Path):
    """The main folder of the git repository whose top is p, or None. A worktree and a submodule belong to the repository they come from, if
    that repository knows them: a copied or prepared `.git` file must not lead into the team of another project."""
    g = p / ".git"; real = lambda *x: Path(os.path.realpath(os.path.join(*x)))
    if os.path.isdir(g): return p
    if not os.path.isfile(g): return None
    try:
        d = real(p, g.read_text().partition("gitdir:")[2].strip()); m = re.match(r"(.+?)/\.git/(?:worktrees/[^/]+/)?modules/", f"{d}/")
        if (d / "commondir").is_file():      # a worktree
            if real(d, (d / "gitdir").read_text().strip()) != real(g): return p
            d = real(d, (d / "commondir").read_text().strip())
            if d.name == ".git": return d.parent
            return d.parent if (d.parent / ".git").is_file() and real(d.parent, (d.parent / ".git").read_text().partition("gitdir:")[2].strip()) == d else d      # a bare one, alone or in the folder of its project
        if m:      # a submodule
            back = re.search(r"^\s*worktree\s*=\s*(.+?)\s*$", (d / "config").read_text(), re.M)
            if back and real(d, back[1].strip('"')) == p: return repository(Path(m[1])) or p
    except (OSError, ValueError): pass
    return p


def there(p: Path) -> bool:
    """Does it exist? Yes also when a sandbox does not let us look, so that nobody is told that something is missing which is not."""
    try: os.stat(p); return True
    except (FileNotFoundError, NotADirectoryError): return False
    except OSError: return True


def owner(h: Path):
    """The project folder that a team was made for, or None for a team in a folder of its own."""
    try: x = (h / "project").read_text(encoding="utf-8", errors="surrogateescape").rstrip("\n")
    except OSError: return None
    return Path(x) if x else None


def prepare(h: Path):
    """Make the folder of a team. One for the project we are in keeps the path of that project."""
    if h.parent == TEAMS and not there(TEAMS): make_private(TEAMS)      # one that exists, maybe behind a link, stays as it is
    make_private(h)
    try: p = project()
    except OSError: return      # the current folder is gone; the team is known by its own path
    if h == team(p) and not owner(h): t = h / f"project.{os.getpid()}"; t.write_text(f"{p}\n", encoding="utf-8", errors="surrogateescape"); t.replace(h / "project")


def run_dir(h: Path) -> Path:
    """Short folder in /tmp for the socket and the file mailbox. Agent sandboxes allow writes to /tmp,
    and a Unix socket path must stay under about 104 bytes."""
    tag = hashlib.sha256(str(h).encode()).hexdigest()[:8]
    return Path(f"/tmp/comms-{os.getuid()}-{tag}")


def make_private(p: Path, clear=False) -> Path:
    """Create a folder only this user can open, and refuse one that somebody else prepared. `clear`: for /tmp, where agents can
    write, so a link or a file that one of them put in its place is taken away."""
    if clear and os.path.lexists(p) and not stat.S_ISDIR(os.lstat(p).st_mode):
        try: os.unlink(p)
        except OSError: pass        # it belongs to another user: refused below
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(p)
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        raise SystemExit(f"comms: {p} is a link or belongs to another user; refusing to use it")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(p, 0o700)
    return p


def named(x: str) -> bool:
    """Is this the name of something that is not a file, such as exp:abc or gpu:0? A file with such a name is written ./exp:abc"""
    return bool(re.fullmatch(r"[a-z][a-z0-9_-]*:\S+", x))


def full(x: str) -> str:
    """The full path for one typed in this folder. `..` after a link depends on where the link leads, so then the disk decides."""
    p = os.path.join(os.getcwd(), x); return os.path.realpath(p) if ".." in p.split("/") else os.path.normpath(p)


def spots(x: str, disk=True):
    """Where a path is, in two ways: by its name and by the disk's own numbers, each with every folder above it and itself last. The numbers see
    through links, hard links and /System/Volumes/Data. The names hold when a file appears, goes or is replaced between two looks. `x` is resolved already."""
    if named(x): return [x], [x]
    n = unicodedata.normalize("NFC", x).casefold().removeprefix("/system/volumes/data") or "/"
    names = [str(p) for p in (*reversed(Path(n).parents), Path(n))]
    if not disk: return names, None
    out, at = [], ()
    for p in (*reversed(Path(x).parents), Path(x)):
        try: st = os.stat(p); at = (st.st_dev, st.st_ino)
        except OSError: at = (at, unicodedata.normalize("NFC", p.name).casefold())
        out.append(at)
    return names, out


def touch(a, b) -> bool:
    """Is one of these two the other, or inside it?"""
    return any(p[-1] in q or q[-1] in p for p, q in zip(a, b) if p and q)


def cli_command(h: Path) -> str:
    """The exact command an agent should type to reach this home."""
    return f"{shlex.quote(str(CLI))} --home {shlex.quote(str(h))}"
