# Working on research-sources

`rsrc` reads each source in one of two ways: it asks a free public service, or it loads the page in the user's own signed-in browser. The README's "How it works" table shows which way each source uses.

- **No API keys and no paid services.** A source or backend that needs a vendor key, a paid plan, a proxy or a scraping service is out of scope, however well it is built. Say so to the user before writing one.
- **The user's own session only.** Where a source needs an account, `rsrc` acts as the account the user is signed in to on their own machine, and it only reads.
- **A new source, command or backend needs an agreed issue first.** A bug fix does not.

Before you change code, read [CONTRIBUTING.md](CONTRIBUTING.md). It has the setup and the rules every change must keep true. The pull request template lists what to show.
