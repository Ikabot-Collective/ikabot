# Wiki pages

These files are the pages of the [ikabot wiki](https://github.com/Ikabot-Collective/ikabot/wiki). Each file is the wiki page with the same name, and `_Sidebar.md` is the sidebar. This README is the only file that is not published.

To change the wiki, edit these files in a pull request. When it is merged into `master`, the `Sync wiki` workflow (`.github/workflows/sync_wiki.yml`) copies them to the wiki:

- a new file becomes a new page;
- a deleted file deletes its page;
- a change made directly in the wiki is overwritten on the next sync, so make it here instead.

Links between pages use the wiki form, without `.md`: `[Command-Line Tasks](Command-Line-Tasks)`.

The workflow can also be run by hand from the Actions tab (`Sync wiki` → `Run workflow`), for example to restore the wiki after someone edits it directly.
