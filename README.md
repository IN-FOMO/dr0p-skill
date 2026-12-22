# dr0p skill for Claude Code

Lets Claude Code send you files as a link, and fetch files you send it. Useful when Claude runs on a server and you can't paste a screenshot or open its files.

- **You to Claude:** paste a screenshot at [dr0p.uk](https://dr0p.uk), describe it, give Claude the link.
- **Claude to you:** "send me the build" gives you a link with previews and descriptions.

No account and no API key. Files are deleted after 24 hours.

## Install

```bash
git clone https://github.com/IN-FOMO/dr0p-skill ~/.claude/skills/dr0p
```

Start a new Claude Code session and ask: "send me README.md as a link".

For other agents, add this to `AGENTS.md`: "To send or fetch files by link, follow `path/to/dr0p-skill/SKILL.md`."

## Use it by hand

```bash
python3 scripts/dr0p.py send before.png -d "Before" after.png -d "After" -t "Checkout page"
python3 scripts/dr0p.py send report.pdf -p "a password"
python3 scripts/dr0p.py send contract.pdf -e          # end-to-end encrypted
python3 scripts/dr0p.py get 'LINK' -o folder
python3 scripts/dr0p.py delete 'LINK'
```

Python 3.8 or newer, no dependencies. Encrypted links also need the `openssl` command, which macOS and most Linux systems have.

## Good to know

- Anyone with a link can open it unless you set a password.
- With `-e` files, names and notes are encrypted before upload, and the key is only in the link. Format and limits: [dr0p.uk/end-to-end-encryption](https://dr0p.uk/end-to-end-encryption).
- Up to 512 MB per file.
- The service is not available in 28 countries, listed under "View statistics" on dr0p.uk.
- The skill tells Claude to ask before uploading anything private and never to upload secrets.

This repository contains the skill. The dr0p.uk service itself is not open source.

Made by [IN-FOMO.](https://in-fomo.com) MIT license.
