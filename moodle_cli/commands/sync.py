from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from moodle_cli.core.config import Config
from moodle_cli.core.api import MoodleClient, MoodleError
from moodle_cli.core.downloader import FileDownloader
from moodle_cli.core.state import StateManager
from moodle_cli.commands.check import inspect_updates, REDOWNLOAD_REASONS
from moodle_cli.ui.console import console, display_sync_summary
from moodle_cli.ui.progress import create_download_progress, format_progress_filename


def _download_batch(
    config: Config,
    items: List[Dict[str, Any]],
    state: StateManager,
) -> Tuple[List[str], List[str], List[str]]:
    client = MoodleClient(config)
    client.ensure_authenticated()

    downloader = FileDownloader(session=client.session)
    downloaded: List[str] = []
    redownloaded: List[str] = []
    failed: List[str] = []
    dirty = False

    progress = create_download_progress()
    try:
        with progress:
            for idx, item in enumerate(items, start=1):
                fname = item["filename"]
                filesize = item.get("filesize") or 0
                task_id = progress.add_task(
                    "download",
                    filename=format_progress_filename(fname),
                    total=filesize or None,
                )

                def update_progress(chunk_len: int, tid: int = task_id) -> None:
                    progress.update(tid, advance=chunk_len)

                try:
                    downloader.download(
                        url=item["url"],
                        token=client.token,
                        dest_path=item["path"],
                        progress_callback=update_progress,
                    )
                    if filesize > 0:
                        progress.update(task_id, completed=filesize)

                    state.record_file(
                        course_id=item["course_id"],
                        module_id=item["module_id"],
                        filename=fname,
                        path=str(item["path"]),
                        timemodified=item.get("timemodified", 0),
                        filesize=filesize,
                        course_name=item["course_name"],
                        module_name=item["module_name"],
                    )
                    dirty = True

                    if item.get("reason") in REDOWNLOAD_REASONS or item.get("is_downloaded"):
                        redownloaded.append(fname)
                    else:
                        downloaded.append(fname)

                    if idx % 10 == 0:
                        state.save()
                        dirty = False

                except Exception as e:
                    failed.append(fname)
                    console.print(f"[red]Failed downloading {fname}: {e}[/red]")
    finally:
        if dirty:
            state.save()

    return downloaded, redownloaded, failed


def download_file_items(config: Config, items: List[Dict[str, Any]]) -> bool:
    if not items:
        console.print("[yellow]No files selected.[/yellow]")
        return True

    state = StateManager(config.state_file)
    try:
        downloaded, redownloaded, failed = _download_batch(config, items, state)
    except MoodleError as e:
        console.print(f"[red]Download failed: {e}[/red]")
        return False

    display_sync_summary(downloaded, redownloaded, 0, failed=failed)
    console.print(f"[green]Saved to:[/green] [cyan]{config.download_dir}[/cyan]")
    return len(failed) == 0


def run_sync(
    config: Config,
    course_filter: Optional[List[int]] = None,
    dry_run: bool = False,
    force: bool = False,
) -> bool:
    try:
        with console.status("[bold cyan]Scanning courses and evaluating diffs...[/bold cyan]"):
            pending, new_mods, synced_count = inspect_updates(config, course_filter, force=force)

        if not pending:
            console.print("[green]All courses are up to date.[/green]")
            display_sync_summary([], [], synced_count)
            return True

        if dry_run:
            console.print(f"[yellow]Dry-run: {len(pending)} files to download.[/yellow]")
            for p in pending:
                console.print(f"  {p['course_name']} -> {p['filename']} ({p['reason']})")
            return True

        console.print(f"[bold cyan]Downloading {len(pending)} files...[/bold cyan]")

        state = StateManager(config.state_file)
        downloaded, redownloaded, failed = _download_batch(config, pending, state)

        if new_mods:
            now_iso = datetime.now().isoformat()
            for mod in new_mods:
                state.record_module(mod["course_id"], mod["module_id"], now_iso)
            state.save()

        display_sync_summary(downloaded, redownloaded, synced_count, failed=failed)
        console.print(f"[green]Saved to:[/green] [cyan]{config.download_dir}[/cyan]")
        return len(failed) == 0

    except MoodleError as e:
        console.print(f"[red]Sync failed: {e}[/red]")
        return False
