# quanta-files

Filesystem nodes. Standard library only (File Watch uses `watchfiles` when installed).
Capability: `filesystem`.

## Path rule

Every node takes its path from the `path` input when connected and set, else from the `path`
parameter. `~` expands to your home folder. Relative paths resolve against the workflow setting
`settings.files.base_directory` when it is set, else against the working directory of the
QUANTA process. The SQLite extension follows the same rule.

## Nodes (System/Files)

| Node | Identifier | Notes |
|---|---|---|
| Read Text File | `quanta.files.read_text` | encoding, errors; newlines normalised to `\n`; `max_size` guard |
| Read Binary File | `quanta.files.read_binary` | bytes; `max_size` guard |
| Write Text File / Write Binary File | `quanta.files.write_text` / `write_binary` | `if_exists`: replace, atomic (temporary file then rename) or error; `create_directories`; text `newline` lf/crlf/keep |
| Append Text File / Append Binary File | `quanta.files.append_text` / `append_binary` | `line_break` adds a newline per append |
| File Exists | `quanta.files.exists` | exists, is_file, is_dir; never fails |
| File Information | `quanta.files.info` | size, modified, created, name, suffix |
| Directory List | `quanta.files.list_directory` | glob `pattern`, `recursive`, files/directories filter, hidden entries, `max_entries` (then `truncated`) |
| Directory Create | `quanta.files.create_directory` | `parents`, `exist_ok` |
| File Copy | `quanta.files.copy` | files (with timestamps) or folders; refuses to overwrite unless `overwrite`, and with `overwrite` a folder is replaced, not merged |
| File Move | `quanta.files.move` | destructive; see below |
| File Delete | `quanta.files.delete` | destructive; folders need `recursive`; refuses filesystem roots, the home, working and base folders and any folder that contains them |
| Path Join / Path Split | `quanta.files.path_join` / `path_split` | pure string operations |
| File Watch | `quanta.files.watch` | streaming; events `created`, `modified`, `deleted`, `changed` |

## Destructive nodes

File Move and File Delete declare `side_effects` and the automatic policy `never`: they run
only when their `@exec` input receives an event (for example from a button or the `@done` of
an earlier step) or when the workflow instance sets `timing.auto` explicitly. Connecting a path
alone never deletes or moves anything. Writes and copies refuse to overwrite unless asked.

## File Watch

`backend`: `poll` compares modification time and size every `interval` (works everywhere,
including network drives); `watchfiles` uses operating-system notifications; `auto` picks
watchfiles when it is installed. A watch keeps running until the run stops or the node is
activated again with a new path.

## Limitations

No permission or ownership changes, no symbolic-link creation, no file locking. Timestamps
are seconds since the epoch. Polling can miss a change that is undone within one interval.
