import os
from pathlib import Path

# Exact directory names to skip (never descended into)
EXCLUDE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "ENV",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "dist",
    # "build",
    "coverage",
    ".next",
    ".nuxt",
    ".turbo",
    ".vercel",
    "node_modules",
    ".idea",
    ".vscode",
    "myfiles",
}

# Exact file names to skip in both the code dump and the project tree
EXCLUDE_FILES = {
    ".DS_Store",
    "Thumbs.db",
    ".coverage",
    "combine_py_files.py",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
}

# File extensions to skip in both the code dump and the project tree
EXCLUDE_SUFFIXES = {
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".pyc",
    ".pyo",
    ".pyd",
    ".log",
    ".tmp",
}

# Files whose contents should be written to the combined text file
INCLUDE_EXTENSIONS = {
    ".py",
    ".md",
    # ".js", "jsx",
    # ".ts", ".tsx",
    # ".yaml", ".yml", ".json"
}

# Lowercase exact filenames whose contents should also be included
INCLUDE_FILENAMES = {
    "setup.py",
    "readme.md",
    "manifest.in",
    "tox.ini",
    # "requirements.txt", "pyproject.toml",
}


def _is_excluded_dir(name: str) -> bool:
    return name in EXCLUDE_DIRS or name.endswith(".egg-info")


def _is_excluded_file(file_path: Path, skip_paths: set[Path]) -> bool:
    if file_path.name in EXCLUDE_FILES:
        return True
    if file_path.suffix.lower() in EXCLUDE_SUFFIXES:
        return True
    if file_path.resolve() in skip_paths:
        return True
    return False


def write_python_files_to_text(directory: str, output_file: str) -> None:
    """Write selected project source files to a single output file."""
    root_dir = Path(directory).resolve()
    output_path = Path(output_file).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    skip_paths = {output_path}
    if "__file__" in globals():
        skip_paths.add(Path(__file__).resolve())

    with output_path.open("w", encoding="utf-8") as outfile:
        outfile.write("# Python Project Code\n\n")

        for current_root, dirs, files in os.walk(root_dir, topdown=True):
            # Prune excluded directories in-place so os.walk never enters them
            dirs[:] = sorted(
                (d for d in dirs if not _is_excluded_dir(d)),
                key=str.lower,
            )

            current_path = Path(current_root)
            for filename in sorted(files, key=str.lower):
                file_path = current_path / filename

                if _is_excluded_file(file_path, skip_paths):
                    continue

                ext = file_path.suffix.lower()
                if ext not in INCLUDE_EXTENSIONS and filename.lower() not in INCLUDE_FILENAMES:
                    continue

                relative_path = file_path.relative_to(root_dir).as_posix()
                print(relative_path)

                try:
                    content = file_path.read_text(encoding="utf-8")
                    outfile.write(f"## {relative_path}\n")
                    outfile.write(f"{content}\n\n")
                except (UnicodeDecodeError, PermissionError) as e:
                    outfile.write(f"## {relative_path}\nError reading file: {e}\n\n")
                except OSError as e:
                    outfile.write(f"## {relative_path}\nUnexpected error reading file: {e}\n\n")


def get_project_structure(
    directory: str,
    output_file: str,
    max_depth: int | None = None,
) -> None:
    """Append a clean, pruned directory tree of the project."""
    root_dir = Path(directory).resolve()
    output_path = Path(output_file).resolve()

    skip_paths = {output_path}
    if "__file__" in globals():
        skip_paths.add(Path(__file__).resolve())

    with output_path.open("a", encoding="utf-8") as outfile:
        outfile.write("\n# Project Structure\n\n")
        outfile.write("```\n")
        outfile.write(f"{root_dir.name}/\n")

        def print_tree(dir_path: Path, prefix: str = "", depth: int = 0) -> None:
            if max_depth is not None and depth >= max_depth:
                return

            try:
                entries = list(dir_path.iterdir())
            except (PermissionError, OSError):
                return

            filtered: list[Path] = []
            for item in entries:
                if item.is_dir():
                    if not _is_excluded_dir(item.name):
                        filtered.append(item)
                else:
                    if not _is_excluded_file(item, skip_paths):
                        filtered.append(item)

            # Sort directories first, then files, both alphabetically
            filtered.sort(key=lambda p: (not p.is_dir(), p.name.lower()))

            for index, item in enumerate(filtered):
                is_last = index == len(filtered) - 1
                connector = "└── " if is_last else "├── "

                if item.is_dir():
                    outfile.write(f"{prefix}{connector}{item.name}/\n")
                    extension = "    " if is_last else "│   "
                    print_tree(item, prefix + extension, depth + 1)
                else:
                    outfile.write(f"{prefix}{connector}{item.name}\n")

        print_tree(root_dir)
        outfile.write("```\n\n")


if __name__ == "__main__":
    directory_path = r"C:\Users\MayaMukesh\.gemini\antigravity\scratch\finance-skills-agent"
    output_file = "myfiles/combined_python_code.txt"

    write_python_files_to_text(directory_path, output_file)
    get_project_structure(directory_path, output_file)