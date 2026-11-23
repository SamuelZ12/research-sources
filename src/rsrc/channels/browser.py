"""Connect a local Chrome profile shared by Reddit and X."""
from rsrc import chrome
from rsrc import envelope as env
from rsrc.channels.x import auth, connection


def register(subparsers):
    parser = subparsers.add_parser("browser", help="set up Google Chrome for Reddit and X")
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    connect = actions.add_parser("connect", help="open the dedicated profile or connect to local Chrome")
    connect.add_argument("--cdp", metavar="ENDPOINT", help="use an already running loopback Chrome endpoint")
    connect.set_defaults(run=run_connect)


def run_connect(args, ctx):
    try:
        if args.cdp is None:
            endpoint, _ = connection.managed_browser(
                ctx.environ, signin=True, signin_url="about:blank", setup="browser connect")
        else:
            endpoint = args.cdp
            chrome.discover(endpoint)
        connection.save(ctx.environ, endpoint, args.cdp is None)
    except (chrome.ChromeError, auth.CookieError) as e:
        error = str(e)
    except OSError:
        error = "Could not start Chrome or save its connection settings."
    else:
        note = "Connected to Google Chrome. Sign in to Reddit or X in that Chrome window."
        return env.envelope("browser", "connect", {}, "chrome",
                            [env.item(id="chrome", source="chrome", text=note)])
    return env.envelope("browser", "connect", {}, "chrome", error=env.error("config", error))
