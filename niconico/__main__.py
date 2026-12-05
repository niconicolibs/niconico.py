"""Main module for niconico package."""

import argparse
import getpass
import logging
import os
import sys
from pathlib import Path

from niconico import NicoNico, __version__
from niconico.exceptions import LoginFailureError, WatchAPIError

logger = logging.getLogger("niconico.py")


def _consume_session(args: argparse.Namespace) -> str | None:
    """Read a session credential without putting it in process arguments."""
    environment_session = os.environ.pop("NICONICO_USER_SESSION", None)
    if not getattr(args, "session_stdin", False):
        return environment_session
    session = (
        getpass.getpass("Niconico user_session: ")
        if sys.stdin.isatty()
        else sys.stdin.readline()
    )
    return session.rstrip("\r\n") or None


def command_details(args: argparse.Namespace) -> None:
    """Show video details."""
    logger.debug("Starting command: details for video %s", args.id)
    client = NicoNico()
    video = client.video.get_video(args.id)
    if video is None:
        logger.error("Video not found")
        return
    logger.debug("Loaded video details for %s", args.id)
    if args.output is None:
        logger.info(video.model_dump_json(indent=2, by_alias=True))
    else:
        with args.output.open("w") as f:
            f.write(video.model_dump_json(by_alias=True))
        logger.info("Saved to %s", args.output)


def command_quality(args: argparse.Namespace) -> None:
    """Show video quality."""
    logger.debug("Starting command: quality for video %s", args.id)
    client = NicoNico()
    session = _consume_session(args)
    if session is not None:
        try:
            client.login_with_session(session)
            logger.debug("Logged in with session")
        except LoginFailureError:
            logger.exception("Login failed")
        logger.debug("is_premium: %s", client.premium)
    try:
        watch_data = client.video.watch.get_watch_data(args.id)
    except WatchAPIError:
        logger.exception("An error has occurred")
        return
    logger.debug("Loaded watch data for %s", args.id)
    outputs = client.video.watch.get_outputs(watch_data)
    logger.info("Label\tVideo, Audio")
    for output_key, output in outputs.items():
        logger.info("%s:\t%s", output_key, ", ".join(output))


def command_download(args: argparse.Namespace) -> None:
    """Download video."""
    logger.debug("Starting command: download for video %s", args.id)
    client = NicoNico()
    session = _consume_session(args)
    if session is not None:
        try:
            client.login_with_session(session)
            logger.debug("Logged in with session")
        except LoginFailureError:
            logger.exception("Login failed")
        logger.debug("is_premium: %s", client.premium)
    try:
        watch_data = client.video.watch.get_watch_data(args.id)
    except WatchAPIError:
        logger.exception("An error has occurred")
        return
    logger.debug("Loaded watch data for %s", args.id)
    outputs = client.video.watch.get_outputs(watch_data, audio_only=args.audio)
    logger.debug("Outputs: %s", outputs)
    if args.quality is not None:
        if args.quality not in outputs:
            logger.error("This quality is not supported")
            return
        quality = args.quality
        logger.debug("Selected quality: %s", quality)
    else:
        quality = next(iter(outputs))
        logger.debug("Selected quality: %s(best)", quality)
    logger.debug("Downloading video...")
    downloaded_path = client.video.watch.download_video(watch_data, quality, args.output, audio_only=args.audio)
    logger.info("Downloaded to %s", downloaded_path)


def main() -> None:
    """Main function for niconico package."""
    parser = argparse.ArgumentParser(
        description="download video from niconico",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--debug", help="enable debug logging", action="store_true")

    subparsers = parser.add_subparsers(title="commands")

    parser_details = subparsers.add_parser("details", help="show video details")
    parser_details.add_argument("id", help="video id", type=str)
    parser_details.add_argument("-o", "--output", help="output file (default: stdout)", default=None, type=Path)
    parser_details.set_defaults(func=command_details)

    parser_quality = subparsers.add_parser("quality", help="show video quality")
    parser_quality.add_argument("id", help="video id", type=str)
    parser_quality.add_argument(
        "-s",
        "--session-stdin",
        help="read the user_session cookie from stdin or a hidden terminal prompt",
        action="store_true",
    )
    parser_quality.set_defaults(func=command_quality)

    parser_download = subparsers.add_parser("download", help="download video")
    parser_download.add_argument("id", help="video id", type=str)
    parser_download.add_argument(
        "-o",
        "--output",
        help="output file path template",
        default="%(title)s.%(ext)s",
        type=str,
    )
    parser_download.add_argument(
        "-s",
        "--session-stdin",
        help="read the user_session cookie from stdin or a hidden terminal prompt",
        action="store_true",
    )
    parser_download.add_argument("-q", "--quality", help="video quality (default: best)", default=None, type=str)
    parser_download.add_argument("-a", "--audio", help="download audio only", action="store_true")
    parser_download.set_defaults(func=command_download)

    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO, format="%(message)s")

    if hasattr(args, "func"):
        args.func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
