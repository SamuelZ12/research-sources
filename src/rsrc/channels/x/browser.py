import json
import subprocess
import uuid
from pathlib import Path

from rsrc import chrome, ego
from rsrc.channels.x import account, connection, search
from rsrc.channels.x.timeline import account_missing, profile_record
from rsrc.channels.x.auth import CookieError
from rsrc.http import CapReached, HttpError

SCRIPT = Path(__file__).with_suffix(".js")
MESSAGES = {
    "auth_failed": "Ego Lite has no usable X login. Open X in Ego Lite and sign in.",
    "blocked": "X blocked access or requested verification in Ego Lite. Stop here.",
    "upstream_error": "X returned an unrecognized SearchTimeline response.",
    "timeout": "Ego Lite timed out. The search may have reached X.",
    "network_error": "The browser lost its connection to X.",
}

TIMEOUT = 25  # one page script with one X answer
ANSWER_TIMEOUT = 10  # the limit the page scripts set on each X answer


class BrowserError(HttpError):
    def __init__(self, code, message, retry_at=None):
        super().__init__(message)
        self.code = code
        self.retry_at = retry_at


class ReserveReached(Exception):
    """The previous page succeeded but another page would spend the reserve."""


def program(path):
    return path.read_text(encoding="utf-8").replace("/* PAGE */", page_program(path))


def page_program(path):
    source = path.with_name(path.stem + "_page.js").read_text(encoding="utf-8")
    source = source.replace("/* RATE */", SCRIPT.with_name("rate.js").read_text(encoding="utf-8"))
    return source.replace("/* PROJECT_TWEET */", SCRIPT.with_name("project_tweet.js").read_text(encoding="utf-8"))


def missing():
    command = ego.download_command()
    return (f"ego-browser is missing. Install Ego Lite with: {command}" if command else
            f"ego-browser is missing. Ego Lite is not available on {ego.system()}: run rsrc x connect to use Google Chrome")


def execute(script, timeout=TIMEOUT):
    try:
        proc = subprocess.run(["ego-browser", "nodejs"], input=script, text=True, encoding="utf-8",
                              errors="replace", capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise CookieError(missing()) from None
    except subprocess.TimeoutExpired:
        raise BrowserError("timeout", MESSAGES["timeout"]) from None
    if proc.returncode:
        raise BrowserError("blocked", "Ego Lite is unavailable or browser control stopped. " + (
            "To open it on macOS run: open -a 'ego lite'" if ego.PLATFORM == "darwin" else "Start Ego Lite, then rerun."))
    # Split on "\n" only: JSON.stringify leaves U+2028/U+2029/U+0085 unescaped.
    return [line.rstrip("\r") for line in (proc.stdout + "\n" + proc.stderr).split("\n")]


def _lock(file):
    """An exclusive, non-blocking lock held until `file` closes. BlockingIOError (fcntl) or
    PermissionError (msvcrt) if another holder has it."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Searcher(search.Searcher):
    backend = "x-browser"
    command = "search"
    messages = MESSAGES
    page_size = search.PAGE_SIZE

    def __init__(self, client, environ, notes=None):
        super().__init__(client, None, search.query_id_cache(environ))
        self.space = "rsrc X search " + uuid.uuid4().hex
        self.environ = environ
        self.cleanup_needed = False
        self.first = True
        self.notes = notes if notes is not None else []
        self.lock = None
        self.state_path = Path.home() / ".cache/rsrc/x-account.json"
        self.paused_until = None
        self.wait_until = 0  # with --wait, the latest time this command may sleep to

    def __enter__(self):
        if self.client.max_requests < 2:
            raise CookieError(f"{self.backend} needs --max-requests 2 or higher for navigation and search")
        while True:
            self.acquire()
            saved = account.deadline(self.state_path, self.backend, self.command) or 0
            until = max(saved, self.paused_until or 0)  # the save may have failed, so honor our own too
            if until <= account.time():
                self.paused_until = None
                return self
            self.lock.close()
            self.paused_until = until
            if until + 1 > self.wait_until:
                retry_at, message = account.retry(until, f"X {self.command} paused. No request was sent.")
                raise BrowserError("rate_limited", message + account.WAIT_HINT, retry_at)
            self.notes.append(f"Waited for X's {self.command} budget to reset at {account.retry_at(until)}.")
            self.client._sleep(until - account.time() + 1)

    def acquire(self):
        lock_path = self.state_path.with_name("x-browser.lock")
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            self.lock = lock_path.open("a")
        except OSError:
            raise CookieError("Cannot open the X browser lock. Check write access to ~/.cache/rsrc.") from None
        try:
            deadline = self.client._clock() + (self.wait_until - account.time() if self.wait_until else 60)
            while True:
                try:
                    _lock(self.lock)
                    break
                except (BlockingIOError, PermissionError):
                    left = deadline - self.client._clock()
                    if left <= 0:
                        raise CookieError("another X browser command is still running; wait for it to finish") from None
                    self.client._sleep(min(1, left))
        except BaseException:
            self.lock.close()
            raise

    def rest(self):
        """Close the tab and free the lock until X's budget resets, then go on in a new tab."""
        if self.paused_until + 1 > self.wait_until:
            raise ReserveReached()
        if self.client.requests_made + 2 > self.client.max_requests:  # a new tab and one page
            raise CapReached()
        try:
            self.cleanup(None, None, None)
            self.first, self.cleanup_needed = True, False
            self.space = "rsrc X search " + uuid.uuid4().hex
            self.lock.close()
            self.__enter__()
        except (HttpError, CookieError, OSError) as e:  # the tab would not close, or others kept X busy for the hour
            self.notes.append(f"Stopped waiting for X's {self.command} budget: {e}")
            raise ReserveReached() from None

    def __exit__(self, typ, value, tb):
        try:
            self.cleanup(typ, value, tb)
        except (HttpError, CookieError, OSError):
            limited = isinstance(value, BrowserError) and value.retry_at
            reserved = self.paused_until and (value is None or isinstance(value, (ReserveReached, CapReached)))
            if not (limited or reserved):
                raise
            self.notes.append("Could not finish X browser cleanup after the rate limit.")
        finally:
            self.lock.close()

    def cleanup(self, *args):
        if self.cleanup_needed:
            execute(f"const space = (await listTaskSpaces()).find(s => s.name === {json.dumps(self.space)});"
                    "if (space?.ownership === 'agent') {"
                    " const task = await taskSpace(space.id); await task.finish({keep: []}); }")

    def check_rate(self, data):
        self.paused_until = account.reset_time(data)
        if not self.paused_until:
            return
        try:
            # X refused the account: rest both commands. A low budget rests only the command that spent it.
            commands = account.COMMANDS if data.get("error") else (self.command,)
            account.save(self.state_path, self.backend, commands, self.paused_until)
        except OSError:
            self.notes.append("Could not save the X account pause for other sessions.")
        if not data.get("error"):
            return
        retry_at, message = account.retry(self.paused_until, "X rate limited this account.")
        raise BrowserError("rate_limited", message, retry_at)

    def _fetch(self, query, product, cursor, query_id, count):
        if self.paused_until:
            self.rest()
        cost = 2 if self.first else 1
        if self.client.requests_made + cost > self.client.max_requests:
            raise CapReached()
        variables = dict(rawQuery=query, product=product, querySource="typed_query", count=count)
        if cursor:
            variables["cursor"] = cursor
        config = dict(space=self.space, first=self.first, variables=variables, features=search.FEATURES,
                      application=search.BEARER, id=query_id)
        self.client.requests_made += cost
        try:
            data = self.evaluate(SCRIPT, config)
        except CookieError:
            self.client.requests_made -= cost
            raise
        self.first = False
        if data.get("dispatched") is False:
            self.client.requests_made -= 1
        self.check_rate(data)
        if data.get("handedOff"):
            self.cleanup_needed = False
            raise BrowserError("blocked", "Complete the X verification in the Ego Lite page handed to you.")
        if code := data.get("error"):
            if code == "query_id_rejected":
                raise search.SearchError(f"SearchTimeline ID {query_id} rejected",
                                         rejected=f"got HTTP {data.get('status', 404)}")
            raise BrowserError(code, self.messages[code])
        records = [search.to_record(tweet) for tweet in data["tweets"]]
        for record in records:
            record["source"] = self.backend
        return records, data["cursor"]

    def evaluate(self, script, config, timeout=TIMEOUT):
        self.cleanup_needed = True
        try:
            lines = execute(ego.script(config, program(script), self.environ), timeout)
        except CookieError:
            self.cleanup_needed = False
            raise
        marked = [line[7:] for line in lines if line.startswith("RSRC_X ")]
        if len(marked) != 1:
            raise BrowserError("blocked", "Ego Lite did not return a response. Check browser control.")
        try:
            return json.loads(marked[0])
        except ValueError:
            raise BrowserError("upstream_error", "Ego Lite returned an invalid JSON response.") from None


class ChromeSearcher(Searcher):
    backend = "x-chrome"
    messages = MESSAGES | {
        "auth_failed": "No usable X login in this Chrome profile. Open X in that profile and sign in.",
        "blocked": "X returned a challenge or blocked the request in Google Chrome. Stop here.",
        "timeout": "Google Chrome timed out. The request may have reached X.",
    }

    def __init__(self, client, environ, notes):
        super().__init__(client, environ, notes)
        self.environ = environ
        self.tab = None

    def cleanup(self, *args):
        if self.tab:
            tab, self.tab = self.tab, None
            tab.__exit__(*args)

    def evaluate(self, script, config, timeout=TIMEOUT):
        if self.tab is None:
            try:
                endpoint, started = connection.resolve(self.environ)
                if started:
                    self.notes.append(connection.STARTED)
                self.tab = chrome.Tab(endpoint).__enter__()
            except chrome.ChromeError as e:
                raise CookieError(str(e)) from None
            except OSError:
                raise CookieError("Could not start Chrome or save its connection settings.") from None
            self.tab.navigate(connection.ORIGIN + "/robots.txt")
        if script == SCRIPT:
            config["path"] = "/i/api/graphql/" + config["id"] + "/SearchTimeline"
        return self.tab.evaluate("(" + page_program(script) + ")(" + json.dumps(config) + ")", timeout)


def session_for(backend, client, environ, notes, wait=False):
    session = (ChromeSearcher if backend == "x-chrome" else Searcher)(client, environ, notes)
    if wait:
        session.wait_until = account.time() + account.MAX_PAUSE
    return session


def timeline(session, handle, limit, found):
    """Fill `found` as `rsrc.channels.x.timeline.timeline` does. Returns `meta.truncated`."""
    client = session.client
    session.command = "timeline"
    if client.max_requests < 3:
        raise CookieError(f"{session.backend} needs --max-requests 3 or higher for navigation, lookup and timeline")
    with session:
        config = dict(reserve=account.RESERVE, handle=handle, limit=limit, maxRequests=client.max_requests,
                      space=session.space, application=search.BEARER,
                      ops=json.loads(SCRIPT.with_name("timeline_ops.json").read_text(encoding="utf-8")))
        while True:
            spent, client.requests_made = client.requests_made, client.max_requests
            try:
                # The navigation is one of maxRequests; TIMEOUT covers it and the first answer.
                data = session.evaluate(SCRIPT.with_name("timeline.js"), config,
                                        TIMEOUT + ANSWER_TIMEOUT * (config["maxRequests"] - 2))
            except CookieError:
                client.requests_made = spent
                raise
            client.requests_made = spent + data["requests"]
            if data.get("account"):
                found.update(account=profile_record(data["account"]),
                             posts={entry["tweet"]["rest_id"]: record(entry, session.backend) for entry in data["tweets"]})
            session.check_rate(data)
            if data.get("truncated") != "rate_limited":
                break
            try:
                session.rest()
            except CapReached:
                data["capped"] = True
                break
            except ReserveReached:
                break
            config |= dict(space=session.space, maxRequests=client.max_requests - client.requests_made,
                           resume={key: data.get(key) for key in ("account", "tweets", "cursor")})
        if data.get("handedOff"):
            session.cleanup_needed = False
            raise BrowserError("blocked", "Complete the X verification in the Ego Lite page handed to you.")
        if data.get("error") == "not_found":
            raise account_missing(handle, data.get("reason"))
        if code := data.get("error"):
            raise BrowserError(code, "X returned an unrecognized account timeline" if code == "upstream_error"
                               else session.messages[code])
        return "request_cap" if data.get("capped") else data.get("truncated")


def record(entry, backend):
    row = search.to_record(entry["tweet"]) | {"source": backend}
    return row | {"reposted_by": entry["reposted_by"]} if entry.get("reposted_by") else row
