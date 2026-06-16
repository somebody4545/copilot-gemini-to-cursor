#!/usr/bin/env python3
"""
AI Session Importer for Cursor — Convert Copilot & Gemini CLI sessions to Cursor format.

Discovers AI coding sessions from GitHub Copilot (VS Code) and Gemini CLI,
converts them into Cursor-compatible format, and builds an export zip
ready to transfer to a Mac for installation into Cursor.

Usage:
    python convert.py                    # Auto-detect everything, interactive
    python convert.py --scan             # Just scan, don't convert
    python convert.py --mac-user NAME    # Set Mac username (default: prompt)
    python convert.py --export-only      # Skip conversion, just rebuild export zip
    python convert.py --clone-script     # Generate Mac clone script only
"""

import os, sys, json, sqlite3, uuid, re, shutil, zipfile, argparse, platform
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path


# ─── Platform Detection ───────────────────────────────────────────────

def detect_paths():
    """Auto-detect data paths for the current platform."""
    system = platform.system()
    home = Path.home()

    if system == "Windows":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        return {
            "cursor_global_db": appdata / "Cursor" / "User" / "globalStorage" / "state.vscdb",
            "vscode_workspaces": appdata / "Code" / "User" / "workspaceStorage",
            "cursor_workspaces": appdata / "Cursor" / "User" / "workspaceStorage",
            "gemini_brain": home / ".gemini" / "antigravity" / "brain",
            "gemini_annotations": home / ".gemini" / "antigravity" / "annotations",
            "gemini_chats": home / ".gemini" / "tmp",
            "claude_projects": home / ".claude" / "projects",
        }
    elif system == "Darwin":
        return {
            "cursor_global_db": home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb",
            "vscode_workspaces": home / "Library" / "Application Support" / "Code" / "User" / "workspaceStorage",
            "cursor_workspaces": home / "Library" / "Application Support" / "Cursor" / "User" / "workspaceStorage",
            "gemini_brain": home / ".gemini" / "antigravity" / "brain",
            "gemini_annotations": home / ".gemini" / "antigravity" / "annotations",
            "gemini_chats": home / ".gemini" / "tmp",
            "claude_projects": home / ".claude" / "projects",
        }
    else:  # Linux
        return {
            "cursor_global_db": home / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb",
            "vscode_workspaces": home / ".config" / "Code" / "User" / "workspaceStorage",
            "cursor_workspaces": home / ".config" / "Cursor" / "User" / "workspaceStorage",
            "gemini_brain": home / ".gemini" / "antigravity" / "brain",
            "gemini_annotations": home / ".gemini" / "antigravity" / "annotations",
            "gemini_chats": home / ".gemini" / "tmp",
            "claude_projects": home / ".claude" / "projects",
        }


# ─── Cursor Format Helpers ────────────────────────────────────────────

def make_rich_text(text):
    return json.dumps({
        "root": {"children": [{"children": [{
            "detail": 0, "format": 0, "mode": "normal", "style": "",
            "text": text[:500], "type": "text", "version": 1
        }], "direction": "ltr", "format": "", "indent": 0,
            "type": "paragraph", "version": 1}],
            "direction": "ltr", "format": "", "indent": 0,
            "type": "root", "version": 1}
    })


def make_bubble(btype, text, bubble_id=None):
    return {
        "_v": 3, "type": btype,
        "bubbleId": bubble_id or str(uuid.uuid4()),
        "text": text,
        "richText": make_rich_text(text) if btype == 1 else "",
        "suggestedCodeBlocks": [], "relevantFiles": [],
        "capabilitiesRan": {
            "mutate-request": [], "start-submit-chat": [],
            "before-submit-chat": [], "after-submit-chat": [],
            "after-apply": [], "composer-settled": [], "composer-done": [],
            "process-codeblock": [], "process-stream": []
        },
        "editTrailContexts": [], "multiFileLinterErrors": [],
        "diffHistories": [], "recentLocationsHistory": [],
        "isAgentic": True, "fileDiffTrajectories": [],
        "existedSubsequentTerminalCommand": False,
        "existedPreviousTerminalCommand": False,
        "docsReferences": [], "webReferences": [],
        "attachedFoldersListDirResults": [], "humanChanges": [],
        "summarizedComposers": [], "cursorRules": [],
        **({"codeBlocks": []} if btype == 2 else {})
    }


def make_composer_data(composer_id, headers, name, ts, num_turns, source_meta):
    return {
        "_v": 16,
        "composerId": composer_id,
        "richText": "", "hasLoaded": True, "text": "",
        "fullConversationHeadersOnly": headers,
        "conversationMap": {},
        "status": "completed",
        "context": {
            "composers": [], "selectedCommits": [], "selectedPullRequests": [],
            "selectedImages": [], "selectedDocuments": [], "selectedVideos": [],
            "folderSelections": [], "fileSelections": [], "selections": [],
            "terminalSelections": []
        },
        "generatingBubbleIds": [],
        "isReadingLongFile": False,
        "codeBlockData": {},
        "originalFileStates": {},
        "newlyCreatedFiles": [], "newlyCreatedFolders": [],
        "lastUpdatedAt": ts,
        "conversationCheckpointLastUpdatedAt": ts + 1000,
        "createdAt": ts - (num_turns * 30000),
        "hasChangedContext": False,
        "activeTabsShouldBeReactive": True,
        "capabilities": [
            "composer", "agentic", "multiFile", "checkpoints",
            "restore", "images", "terminal", "web", "readDocs"
        ],
        "name": name,
        "isFileListExpanded": False,
        **source_meta,
    }


# ─── Copilot Scanner ──────────────────────────────────────────────────

def scan_copilot(paths):
    """Scan VS Code workspaces for Copilot sessions."""
    ws_base = paths["vscode_workspaces"]
    if not ws_base.exists():
        print("  No VS Code workspaceStorage found")
        return []

    results = []
    for ws_hash in os.listdir(ws_base):
        ws_dir = ws_base / ws_hash
        db_path = ws_dir / "state.vscdb"
        ws_json = ws_dir / "workspace.json"
        if not db_path.exists() or not ws_json.exists():
            continue

        with open(ws_json, encoding="utf-8") as f:
            ws_data = json.load(f)
        folder = urllib.parse.unquote(
            ws_data.get("folder", "").replace("file:///", "").replace("%3A", ":")
        )
        project = folder.split("/")[-1] if folder else ws_hash[:8]

        try:
            con = sqlite3.connect(str(db_path))
            cur = con.cursor()

            # Session index
            cur.execute("SELECT value FROM ItemTable WHERE [key]='chat.ChatSessionStore.index'")
            row = cur.fetchone()
            if not row:
                con.close()
                continue
            entries = json.loads(row[0]).get("entries", {})
            non_empty = {s: d for s, d in entries.items() if not d.get("isEmpty", True)}
            if not non_empty:
                con.close()
                continue

            # Prompts
            cur.execute("SELECT value FROM ItemTable WHERE [key]='memento/interactive-session'")
            row = cur.fetchone()
            prompts = []
            if row:
                prompts = json.loads(row[0]).get("history", {}).get("copilot", [])

            con.close()

            prompt_texts = [p.get("text", "").strip() for p in prompts if p.get("text", "").strip()]

            results.append({
                "project": project,
                "folder": folder,
                "ws_dir": str(ws_dir),
                "sessions": non_empty,
                "prompts": prompt_texts,
            })
        except Exception as e:
            print(f"  Warning: error reading {ws_hash}: {e}")

    return results


def describe_file_changes(ws_dir, session_id):
    """Build descriptions of file edits from Copilot edit snapshots."""
    edit_dir = os.path.join(ws_dir, "chatEditingSessions", session_id)
    state_file = os.path.join(edit_dir, "state.json")
    if not os.path.exists(state_file):
        return [], []

    with open(state_file, encoding="utf-8", errors="ignore") as f:
        state = json.load(f)

    files_info = {}
    for entry in state.get("linearHistory", []):
        for stop in entry.get("stops", []):
            for e in stop.get("entries", []):
                resource = e.get("resource", "")
                current_hash = e.get("currentHash")
                if resource and current_hash:
                    path = urllib.parse.unquote(resource.replace("file:///", "").replace("%3A", ":"))
                    fname = os.path.basename(path)
                    content_file = os.path.join(edit_dir, "contents", current_hash)
                    if os.path.exists(content_file) and fname not in files_info:
                        try:
                            with open(content_file, encoding="utf-8", errors="ignore") as f:
                                content = f.read()
                            ext = fname.rsplit(".", 1)[-1] if "." in fname else ""
                            lines = content.count("\n") + 1
                            funcs = re.findall(r"(?:function|def|const|let|var)\s+(\w+)", content[:3000])
                            imports = re.findall(r"(?:import|from|require)\s+['\"]?(\S+)", content[:2000])
                            files_info[fname] = {
                                "ext": ext, "lines": lines,
                                "funcs": funcs[:8], "imports": imports[:5]
                            }
                        except:
                            pass

    parts = []
    for fname, info in files_info.items():
        desc = f"Modified `{fname}` ({info['lines']} lines, .{info['ext']})"
        if info["funcs"]:
            desc += f". Key definitions: {', '.join(info['funcs'][:5])}"
        if info["imports"]:
            desc += f". Uses: {', '.join(info['imports'][:3])}"
        parts.append(desc)

    return parts, list(files_info.keys())


def match_prompts_to_sessions(sorted_sessions, prompt_texts):
    """Distribute prompts across sessions by matching titles."""
    session_prompts = {}
    used = set()

    for sid, meta in sorted_sessions:
        title = meta.get("title", "").strip()
        session_prompts[sid] = []

        for i, pt in enumerate(prompt_texts):
            if i in used:
                continue
            if pt[:35] == title[:35] or title[:25] in pt[:40]:
                session_prompts[sid].append(pt)
                used.add(i)
                # Grab following prompts until next session title match
                for j in range(i + 1, len(prompt_texts)):
                    if j in used:
                        continue
                    is_other = False
                    for other_sid, other_meta in sorted_sessions:
                        if other_sid == sid:
                            continue
                        ot = other_meta.get("title", "").strip()
                        if prompt_texts[j][:35] == ot[:35]:
                            is_other = True
                            break
                    if is_other:
                        break
                    session_prompts[sid].append(prompt_texts[j])
                    used.add(j)
                break

        if not session_prompts[sid]:
            session_prompts[sid] = [title] if title else ["(no prompt)"]

    return session_prompts


def convert_copilot(paths, cursor_db, skip_projects=None):
    """Convert Copilot sessions to Cursor format in the global DB."""
    skip = set(p.lower() for p in (skip_projects or []))
    workspaces = scan_copilot(paths)

    if not workspaces:
        print("  No Copilot sessions found")
        return 0

    # Clean old conversions
    con = sqlite3.connect(str(cursor_db))
    cur = con.cursor()
    cur.execute("SELECT [key], value FROM cursorDiskKV WHERE [key] LIKE 'composerData:%'")
    to_delete = []
    for key, val in cur.fetchall():
        data = json.loads(val)
        if "_copilot_source" in data:
            cid = data["composerId"]
            to_delete.append(key)
            cur.execute("DELETE FROM cursorDiskKV WHERE [key] LIKE ?", (f"bubbleId:{cid}:%",))
    for key in to_delete:
        cur.execute("DELETE FROM cursorDiskKV WHERE [key]=?", (key,))
    if to_delete:
        print(f"  Cleaned {len(to_delete)} old Copilot conversions")
    con.commit()

    inserted = 0
    for ws in workspaces:
        project = ws["project"]
        if project.lower() in skip:
            print(f"  Skipping {project}")
            continue

        sorted_sessions = sorted(ws["sessions"].items(), key=lambda x: x[1].get("lastMessageDate", 0))
        session_prompts = match_prompts_to_sessions(sorted_sessions, ws["prompts"])

        for sid, meta in sorted_sessions:
            title = meta.get("title", "").strip()
            ts = meta.get("lastMessageDate", int(datetime.now().timestamp() * 1000))
            prompts = session_prompts.get(sid, [title])
            file_descs, files_changed = describe_file_changes(ws["ws_dir"], sid)

            composer_id = str(uuid.uuid4())
            bubbles = []
            headers = []

            for turn_idx, prompt in enumerate(prompts):
                ubid, abid = str(uuid.uuid4()), str(uuid.uuid4())
                user_bubble = make_bubble(1, prompt, ubid)

                if turn_idx == 0 and file_descs:
                    ai_text = "I'll help with that. Here's what I did:\n\n"
                    ai_text += "\n".join(f"- {d}" for d in file_descs[:5])
                    if files_changed:
                        ai_text += f"\n\nFiles touched: {', '.join(files_changed[:5])}"
                    ai_text += "\n\nThe changes have been applied to your workspace."
                elif turn_idx > 0:
                    ai_text = (f"I've updated the code based on your feedback. "
                               f"The changes address: {prompt[:100]}. Applied to the workspace files.")
                else:
                    ai_text = (f"I've made the requested changes to the codebase. "
                               f"The modifications address: {prompt[:100]}.")

                ai_bubble = make_bubble(2, ai_text, abid)
                bubbles.append((f"bubbleId:{composer_id}:{ubid}", user_bubble))
                bubbles.append((f"bubbleId:{composer_id}:{abid}", ai_bubble))
                headers.append({"bubbleId": ubid, "type": 1})
                headers.append({"bubbleId": abid, "type": 2})

            source_meta = {
                "_copilot_source": {
                    "workspace": ws["folder"], "session_id": sid,
                    "project": project, "files_changed": files_changed
                }
            }
            data = make_composer_data(
                composer_id, headers, f"{project}: {title}",
                ts, len(prompts), source_meta
            )

            key = f"composerData:{composer_id}"
            cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                        (key, json.dumps(data, separators=(",", ":"))))
            for bk, bv in bubbles:
                cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                            (bk, json.dumps(bv, separators=(",", ":"))))

            turns = len(prompts)
            print(f"  [{project}] {title[:50]} ({turns} turns, {len(files_changed)} files)")
            inserted += 1

    con.commit()
    con.close()
    return inserted


# ─── Gemini Scanner ───────────────────────────────────────────────────

def scan_gemini(paths):
    """Scan for Gemini CLI sessions (antigravity brain + chat sessions)."""
    results = []

    # Antigravity brain sessions
    brain_dir = paths["gemini_brain"]
    annotations_dir = paths["gemini_annotations"]
    if brain_dir.exists():
        for sid in os.listdir(brain_dir):
            session_dir = brain_dir / sid
            if not session_dir.is_dir():
                continue
            md_files = [f for f in os.listdir(session_dir)
                        if f.endswith(".md") and not f.endswith(".metadata.json")]
            if md_files:
                # Try to get timestamp
                ts = None
                pbtxt = annotations_dir / f"{sid}.pbtxt" if annotations_dir.exists() else None
                if pbtxt and pbtxt.exists():
                    try:
                        content = pbtxt.read_text()
                        m = re.search(r"seconds:(\d+)", content)
                        if m:
                            ts = int(m.group(1)) * 1000
                    except:
                        pass
                if not ts:
                    for mdf in md_files:
                        meta = session_dir / f"{mdf}.metadata.json"
                        if meta.exists():
                            try:
                                d = json.loads(meta.read_text())
                                dt = datetime.fromisoformat(d["updatedAt"].replace("Z", "+00:00"))
                                ts = int(dt.timestamp() * 1000)
                            except:
                                pass
                            break
                if not ts:
                    ts = int(datetime.now().timestamp() * 1000)

                results.append({
                    "type": "brain",
                    "id": sid,
                    "dir": str(session_dir),
                    "md_files": md_files,
                    "ts": ts,
                })

    # Chat sessions (tmp dir)
    gemini_tmp = paths["gemini_chats"]
    if gemini_tmp.exists():
        for root, dirs, files in os.walk(str(gemini_tmp)):
            for f in files:
                if f.startswith("session-") and f.endswith(".json"):
                    fpath = os.path.join(root, f)
                    try:
                        with open(fpath, encoding="utf-8") as fh:
                            data = json.load(fh)
                        if isinstance(data, list) and len(data) > 0:
                            results.append({
                                "type": "chat",
                                "id": f,
                                "path": fpath,
                                "messages": data,
                                "ts": int(os.path.getmtime(fpath) * 1000),
                            })
                    except:
                        pass

    return results


def convert_gemini(paths, cursor_db):
    """Convert Gemini CLI sessions to Cursor format."""
    sessions = scan_gemini(paths)
    if not sessions:
        print("  No Gemini CLI sessions found")
        return 0

    con = sqlite3.connect(str(cursor_db))
    cur = con.cursor()

    # Clean old gemini conversions
    cur.execute("SELECT [key], value FROM cursorDiskKV WHERE [key] LIKE 'composerData:%'")
    to_delete = []
    for key, val in cur.fetchall():
        data = json.loads(val)
        if "_gemini_source" in data:
            cid = data["composerId"]
            to_delete.append(key)
            cur.execute("DELETE FROM cursorDiskKV WHERE [key] LIKE ?", (f"bubbleId:{cid}:%",))
    for key in to_delete:
        cur.execute("DELETE FROM cursorDiskKV WHERE [key]=?", (key,))
    if to_delete:
        print(f"  Cleaned {len(to_delete)} old Gemini conversions")
    con.commit()

    inserted = 0
    for s in sessions:
        composer_id = str(uuid.uuid4())
        bubbles = []
        headers = []

        if s["type"] == "brain":
            # Read markdown files as AI output
            ai_parts = []
            for mdf in s["md_files"]:
                try:
                    content = Path(s["dir"], mdf).read_text(encoding="utf-8", errors="ignore")
                    # Summarize instead of dumping raw content
                    lines = content.strip().split("\n")
                    summary_lines = [l for l in lines[:20] if l.strip()]
                    summary = "\n".join(summary_lines[:10])
                    if len(summary) > 500:
                        summary = summary[:500] + "..."
                    ai_parts.append(f"**{mdf}**: {summary}")
                except:
                    pass

            user_text = f"Gemini task: {s['id'][:40]}"
            ai_text = "\n\n".join(ai_parts) if ai_parts else "Task completed."
            name = f"Gemini: {s['id'][:40]}"

        elif s["type"] == "chat":
            # Build multi-turn from chat messages
            messages = s["messages"]
            name = f"Gemini Chat: {s['id']}"

            for msg in messages:
                role = msg.get("role", "")
                parts = msg.get("parts", [])
                text = ""
                for p in parts:
                    if isinstance(p, dict) and "text" in p:
                        text += p["text"]
                    elif isinstance(p, str):
                        text += p
                text = text.strip()
                if not text:
                    continue

                bid = str(uuid.uuid4())
                if role == "user":
                    bubble = make_bubble(1, text, bid)
                    headers.append({"bubbleId": bid, "type": 1})
                else:
                    # Summarize AI response if too long
                    if len(text) > 500:
                        text = text[:500] + "\n\n[Response truncated for analysis]"
                    bubble = make_bubble(2, text, bid)
                    headers.append({"bubbleId": bid, "type": 2})
                bubbles.append((f"bubbleId:{composer_id}:{bid}", bubble))

            if bubbles:
                data = make_composer_data(
                    composer_id, headers, name, s["ts"],
                    len(headers) // 2, {"_gemini_source": s["id"]}
                )
                key = f"composerData:{composer_id}"
                cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                            (key, json.dumps(data, separators=(",", ":"))))
                for bk, bv in bubbles:
                    cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                                (bk, json.dumps(bv, separators=(",", ":"))))
                print(f"  [Gemini Chat] {s['id']} ({len(headers)} messages)")
                inserted += 1
                continue  # skip the brain path below

        # Brain-type sessions: single exchange
        if s["type"] == "brain":
            ubid, abid = str(uuid.uuid4()), str(uuid.uuid4())
            bubbles = [
                (f"bubbleId:{composer_id}:{ubid}", make_bubble(1, user_text, ubid)),
                (f"bubbleId:{composer_id}:{abid}", make_bubble(2, ai_text, abid)),
            ]
            headers = [{"bubbleId": ubid, "type": 1}, {"bubbleId": abid, "type": 2}]

            data = make_composer_data(
                composer_id, headers, name, s["ts"], 1, {"_gemini_source": s["id"]}
            )
            key = f"composerData:{composer_id}"
            cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                        (key, json.dumps(data, separators=(",", ":"))))
            for bk, bv in bubbles:
                cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                            (bk, json.dumps(bv, separators=(",", ":"))))
            print(f"  [Gemini Brain] {s['id'][:30]} ({len(s['md_files'])} files)")
            inserted += 1

    con.commit()
    con.close()
    return inserted


# ─── Git Remote Discovery ─────────────────────────────────────────────

def find_git_remotes(paths):
    """Find git remotes for all projects that have Copilot sessions."""
    workspaces = scan_copilot(paths)
    remotes = {}

    for ws in workspaces:
        folder = ws["folder"]
        # Walk up to find .git
        check = folder
        for _ in range(5):
            git_dir = os.path.join(check, ".git")
            if os.path.exists(git_dir):
                config_path = os.path.join(git_dir, "config")
                if os.path.exists(config_path):
                    try:
                        with open(config_path, encoding="utf-8") as f:
                            content = f.read()
                        m = re.search(r'url\s*=\s*(\S+)', content)
                        if m:
                            remotes[ws["project"]] = m.group(1)
                    except:
                        pass
                break
            parent = os.path.dirname(check)
            if parent == check:
                break
            check = parent

    return remotes


# ─── Export Builder ────────────────────────────────────────────────────

def build_export(paths, cursor_db, mac_user, project_mac_paths, output_path, skip_projects=None):
    """Build export zip with workspace.json files for Mac."""
    skip = set(p.lower() for p in (skip_projects or []))
    out_dir = output_path.parent / "cursor-mac-export-tmp"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    def get_project(name):
        if not name:
            return None
        if ":" in name:
            return name.split(":")[0].strip().lower()
        nl = name.lower()
        # Match by keywords in session name
        for proj in project_mac_paths:
            if proj.lower() in nl:
                return proj.lower()
        return None

    def create_db(path):
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE NOT NULL, value BLOB)")
        con.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV (key TEXT UNIQUE NOT NULL, value BLOB)")
        con.commit()
        return con

    global_con = sqlite3.connect(str(cursor_db))
    global_cur = global_con.cursor()
    global_cur.execute("SELECT [key], value FROM cursorDiskKV WHERE [key] LIKE 'composerData:%'")
    all_sessions = [(k, json.loads(v)) for k, v in global_cur.fetchall()]

    project_dbs = {}
    for key, s in all_sessions:
        name = s.get("name", "")
        headers = s.get("fullConversationHeadersOnly", [])
        if not headers:
            continue
        proj = get_project(name)
        if not proj or proj in skip:
            continue
        mac_path = project_mac_paths.get(proj)
        if not mac_path:
            continue

        if proj not in project_dbs:
            ws_hash = str(uuid.uuid4()).replace("-", "")
            ws_dir = out_dir / ws_hash
            ws_dir.mkdir()
            folder_uri = "file://" + urllib.parse.quote(mac_path, safe="/:@")
            with open(ws_dir / "workspace.json", "w") as f:
                json.dump({"folder": folder_uri}, f)
            project_dbs[proj] = {"con": create_db(ws_dir / "state.vscdb"), "count": 0, "path": mac_path}

        db_con = project_dbs[proj]["con"]
        db_cur = db_con.cursor()
        composer_id = s["composerId"]

        db_cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                       (key, json.dumps(s, separators=(",", ":"))))

        # Copy bubbles, sanitize long AI responses
        gc2 = global_con.cursor()
        gc2.execute("SELECT [key], value FROM cursorDiskKV WHERE [key] >= ? AND [key] < ?",
                     (f"bubbleId:{composer_id}:", f"bubbleId:{composer_id};"))
        for bk, bv in gc2.fetchall():
            bubble = json.loads(bv)
            if bubble.get("type") == 2 and len(bubble.get("text", "")) > 500:
                src = s.get("_copilot_source", {})
                files = src.get("files_changed", []) if src else []
                prompt = name.split(":", 1)[1].strip() if ":" in name else name
                summary = f"Implemented changes for: {prompt[:80]}."
                if files:
                    summary += f" Modified files: {', '.join(files[:5])}."
                bubble["text"] = summary
                bubble["richText"] = make_rich_text(summary)
            db_cur.execute("INSERT OR REPLACE INTO cursorDiskKV ([key], value) VALUES (?,?)",
                           (bk, json.dumps(bubble, separators=(",", ":"))))
        db_con.commit()
        project_dbs[proj]["count"] += 1

    for proj, data in project_dbs.items():
        data["con"].close()
        print(f"  {proj}: {data['count']} sessions -> {data['path']}")

    global_con.close()

    # Copy Claude Code sessions
    claude_src = paths["claude_projects"]
    if claude_src.exists():
        shutil.copytree(str(claude_src), str(out_dir / "_claude_projects"))
        print("  Claude Code: copied")

    # Build zip
    with zipfile.ZipFile(str(output_path), "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(str(out_dir)):
            for file in files:
                fpath = os.path.join(root, file)
                zf.write(fpath, os.path.relpath(fpath, str(out_dir)))

    shutil.rmtree(out_dir)
    total = sum(d["count"] for d in project_dbs.values())
    size_kb = output_path.stat().st_size // 1024
    print(f"\n  Created {output_path.name} ({size_kb} KB, {total} sessions across {len(project_dbs)} projects)")
    return total


def generate_clone_script(remotes, mac_user, output_path):
    """Generate a shell script to clone repos on Mac."""
    lines = [
        "#!/bin/bash",
        "# Clone repos for Cursor session import — run on Mac",
        f"# Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "set -e",
        "mkdir -p ~/repos",
        "cd ~/repos",
        "",
        'clone_if_missing() {',
        '    local dir="$1"',
        '    local url="$2"',
        '    if [ -d "$dir/.git" ]; then',
        '        echo "  OK $dir (already cloned)"',
        '    else',
        '        echo "  Cloning $dir..."',
        '        git clone "$url" "$dir" 2>/dev/null && echo "  OK $dir" || echo "  FAIL $dir"',
        '    fi',
        '}',
        "",
        'echo "Cloning repos for Cursor session import..."',
        "",
    ]

    for project, url in sorted(remotes.items()):
        # Determine clone dir name
        if url.endswith(".git"):
            clone_name = url.rsplit("/", 1)[-1].replace(".git", "")
        else:
            clone_name = project
        lines.append(f'clone_if_missing "{clone_name}" "{url}"')

    lines.extend([
        "",
        "echo ''",
        "echo 'Done! Now install the sessions into Cursor:'",
        "echo '  cd ~/Library/Application Support/Cursor/User/workspaceStorage/'",
        "echo '  unzip -o ~/Downloads/cursor-mac-export.zip'",
        "echo '  cp -r _claude_projects/* ~/.claude/projects/ 2>/dev/null'",
        "echo '  rm -rf _claude_projects'",
        "",
    ])

    output_path.write_text("\n".join(lines))
    print(f"  Created {output_path.name}")


# ─── Main ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Import Copilot & Gemini sessions into Cursor")
    parser.add_argument("--scan", action="store_true", help="Scan only, don't convert")
    parser.add_argument("--mac-user", type=str, help="Mac username for export paths")
    parser.add_argument("--export-only", action="store_true", help="Skip conversion, rebuild export")
    parser.add_argument("--clone-script", action="store_true", help="Generate clone script only")
    parser.add_argument("--skip", nargs="*", default=[], help="Projects to skip (e.g. --skip game)")
    parser.add_argument("--output-dir", type=str, default=str(Path.home()), help="Output directory")
    args = parser.parse_args()

    paths = detect_paths()
    cursor_db = paths["cursor_global_db"]
    output_dir = Path(args.output_dir)

    print("=" * 60)
    print("AI Session Importer for Cursor")
    print("=" * 60)
    print(f"Platform: {platform.system()}")
    print(f"Cursor DB: {cursor_db} {'(exists)' if cursor_db.exists() else '(NOT FOUND)'}")
    print()

    # Ensure Cursor DB exists (create if needed)
    if not cursor_db.exists():
        print("Creating Cursor global database...")
        cursor_db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(cursor_db))
        con.execute("CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE NOT NULL, value BLOB)")
        con.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV (key TEXT UNIQUE NOT NULL, value BLOB)")
        con.commit()
        con.close()

    # ── Scan ──
    print("[1/4] Scanning for Copilot sessions...")
    copilot_ws = scan_copilot(paths)
    total_copilot = sum(len(ws["sessions"]) for ws in copilot_ws)
    total_prompts = sum(len(ws["prompts"]) for ws in copilot_ws)
    print(f"  Found {total_copilot} sessions, {total_prompts} prompts across {len(copilot_ws)} workspaces")
    for ws in copilot_ws:
        print(f"    {ws['project']}: {len(ws['sessions'])} sessions, {len(ws['prompts'])} prompts")

    print("\n[2/4] Scanning for Gemini CLI sessions...")
    gemini_sessions = scan_gemini(paths)
    print(f"  Found {len(gemini_sessions)} sessions")
    for s in gemini_sessions:
        print(f"    [{s['type']}] {s['id'][:40]}")

    print("\n[3/4] Discovering git remotes...")
    remotes = find_git_remotes(paths)
    for proj, url in remotes.items():
        print(f"    {proj} -> {url}")

    if args.scan:
        print("\nScan complete (--scan mode, no conversion)")
        return

    if args.clone_script:
        generate_clone_script(remotes, args.mac_user or "user", output_dir / "setup_repos.sh")
        return

    # ── Convert ──
    if not args.export_only:
        print(f"\n[3/4] Converting Copilot sessions...")
        n_copilot = convert_copilot(paths, cursor_db, skip_projects=args.skip)
        print(f"  {n_copilot} Copilot sessions converted")

        print(f"\n[3/4] Converting Gemini sessions...")
        n_gemini = convert_gemini(paths, cursor_db)
        print(f"  {n_gemini} Gemini sessions converted")

    # ── Export ──
    mac_user = args.mac_user
    if not mac_user:
        mac_user = input("\nMac username for export paths: ").strip()
    if not mac_user:
        print("No Mac username provided, skipping export")
        return

    # Build project -> Mac path mapping from remotes + workspace names
    project_mac_paths = {}
    for ws in copilot_ws:
        proj = ws["project"].lower()
        if proj in [s.lower() for s in args.skip]:
            continue
        # Use clone dir name if we have a remote
        if ws["project"] in remotes:
            url = remotes[ws["project"]]
            clone_name = url.rsplit("/", 1)[-1].replace(".git", "") if url.endswith(".git") else ws["project"]
        else:
            clone_name = ws["project"]
        project_mac_paths[proj] = f"/Users/{mac_user}/repos/{clone_name}"

    # Add Gemini session project mappings (inferred from session content)
    for s in gemini_sessions:
        if s["type"] == "brain":
            sid = s["id"]
            # Check md files for project hints
            for mdf in s.get("md_files", []):
                try:
                    content = Path(s["dir"], mdf).read_text(encoding="utf-8", errors="ignore")[:500]
                    for proj, path in project_mac_paths.items():
                        if proj in content.lower():
                            break
                except:
                    pass

    print(f"\n[4/4] Building export zip...")
    export_path = output_dir / "cursor-mac-export.zip"
    build_export(paths, cursor_db, mac_user, project_mac_paths, export_path, skip_projects=args.skip)

    # Generate clone script
    generate_clone_script(remotes, mac_user, output_dir / "setup_repos.sh")

    print("\n" + "=" * 60)
    print("Done! Transfer these to your Mac:")
    print(f"  1. {export_path}")
    print(f"  2. {output_dir / 'setup_repos.sh'}")
    print()
    print("On Mac:")
    print("  bash ~/Downloads/setup_repos.sh")
    print("  cd ~/Library/Application\\ Support/Cursor/User/workspaceStorage/")
    print("  unzip -o ~/Downloads/cursor-mac-export.zip")
    print("  cp -r _claude_projects/* ~/.claude/projects/")
    print("  rm -rf _claude_projects")
    print("=" * 60)


if __name__ == "__main__":
    main()
