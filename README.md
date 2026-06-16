# AI Session Importer for Cursor

Import your GitHub Copilot and Gemini CLI coding sessions into Cursor so your full AI coding history lives in one place.

If you've been using Copilot in VS Code or Gemini CLI but switched to (or also use) Cursor, your session history is scattered across incompatible formats. This tool converts those sessions into Cursor's native composerData format and packages them for installation.

## Requirements

- Python 3.8+
- No external dependencies (stdlib only)

## Quick Start

```bash
# Full pipeline: scan, convert, and build export
python convert.py --mac-user <your-mac-username>

# Just see what data exists
python convert.py --scan

# Skip specific projects
python convert.py --mac-user <your-mac-username> --skip <project1> <project2>

# Rebuild export without re-converting
python convert.py --mac-user <your-mac-username> --export-only

# Just generate the Mac repo clone script
python convert.py --clone-script
```

## What It Does

1. **Scans** for Copilot sessions in VS Code's `workspaceStorage` (prompts, file edits, session metadata)
2. **Scans** for Gemini CLI sessions (antigravity brain tasks + chat sessions)
3. **Discovers** git remotes for each project
4. **Converts** sessions to Cursor's v16 composerData format with multi-turn conversations
5. **Builds** an export zip with `workspace.json` files pointing to your repo paths
6. **Generates** a shell script to clone all repos

## Installing on Mac

After transferring the output files:

```bash
# Clone repos
bash ~/Downloads/setup_repos.sh

# Install session data into Cursor
cd ~/Library/Application\ Support/Cursor/User/workspaceStorage/
unzip -o ~/Downloads/cursor-mac-export.zip
cp -r _claude_projects/* ~/.claude/projects/
rm -rf _claude_projects
```

Cursor will now show your imported Copilot and Gemini sessions in the composer history.

## Data Sources

| Tool | Location | What's Extracted |
|------|----------|------------------|
| Copilot | `%APPDATA%/Code/User/workspaceStorage/*/state.vscdb` | Prompts, file edit snapshots, session metadata |
| Gemini CLI | `~/.gemini/antigravity/brain/` | Task artifacts (markdown files) |
| Gemini CLI | `~/.gemini/tmp/**/session-*.json` | Chat transcripts |
| Claude Code | `~/.claude/projects/` | Session JSONL files (copied as-is) |

## How Sessions Are Converted

- Copilot sessions become multi-turn Cursor conversations by grouping sequential prompts
- AI responses describe file changes (filenames, line counts, key functions) without raw code dumps
- Each workspace gets a `workspace.json` mapping to the correct repo path for git history matching
