import os
from pathlib import Path

def write_python_files_to_text(directory: str, output_file: str) -> None:
    """
    Write Python file names and content to a single output file.
    
    Args:
        directory (str): Source directory path
        output_file (str): Output file path
    """
    INCLUDE_EXTENSIONS = {
        '.py',
        # '.txt', '.md', '.rst', '.ini', '.toml', '.yaml', '.yml', 
        # '.json', '.csv', '.xlsx'
    }
    
    EXCLUDE_PATTERNS = {
        'venv', 'env', 'ENV', '.git', '__pycache__', '.pytest_cache', 
        'dist', 'build', '.DS_Store', 'coverage', '.coverage', 
        '.mypy_cache', '.tox', '.nox', '.DS_Store'
    }
    
    EXCLUDE_SPECIFIC = {
    'requirements.txt',
    'pyproject.toml'
}

    
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    if output_path.exists():
        output_path.unlink()
    
    with output_path.open('w', encoding='utf-8') as outfile:
        outfile.write("# Python Project Structure\n\n")
        
        for file_path in Path(directory).rglob('*'):
            if file_path.is_dir():
                continue
                
            if any(pattern in str(file_path) for pattern in EXCLUDE_PATTERNS):
                continue
            if any(Path(file_path).resolve().as_posix().find(Path(pattern).as_posix()) != -1 
                   for pattern in EXCLUDE_SPECIFIC):
                continue
                
            file_extension = file_path.suffix.lower()
            file_name = file_path.name.lower()
            
            if (file_extension in INCLUDE_EXTENSIONS or 
                file_name in {'requirements.txt', 'setup.py', 'pyproject.toml', 
                             'README.md', 'MANIFEST.in', 'tox.ini'}):
                
                relative_path = file_path.relative_to(directory)
                print(relative_path)
                
                try:
                    with file_path.open('r', encoding='utf-8') as infile:
                        outfile.write(f'## {relative_path}\n')
                        # outfile.write(f'```{file_extension.lstrip(".") if file_extension else "text"}\n')
                        content = infile.read()
                        outfile.write(f'{content}\n\n')
                        # outfile.write('```\n\n')
                except (UnicodeDecodeError, PermissionError) as e:
                    outfile.write(f'Error reading file: {e}\n\n')
                except Exception as e:
                    outfile.write(f'Unexpected error reading file: {e}\n\n')

def get_project_structure(directory: str, output_file: str) -> None:
    """
    Generate a tree-like structure of the Python project.
    
    Args:
        directory (str): Source directory path
        output_file (str): Output file path
    """
    EXCLUDE_DIRS = {
        'venv', 'env', 'ENV', '.git', 'dist', 'build', '__pycache__',
        '.pytest_cache', 'coverage', '.mypy_cache'
    }
    
    output_path = Path(output_file)
    
    with output_path.open('a', encoding='utf-8') as outfile:
        outfile.write("\n# Project Structure\n\n")
        outfile.write("```\n")
        print(outfile)
        
        def print_tree(dir_path: Path, prefix: str = ""):
            try:
                items = sorted(list(dir_path.iterdir()))
                
                items = [item for item in items 
                        if item.name not in EXCLUDE_DIRS and 
                        not any(excl in str(item) for excl in EXCLUDE_DIRS)]
                
                for index, item in enumerate(items):
                    connector = "└── " if index == len(items) - 1 else "├── "
                    
                    if item.is_dir():
                        outfile.write(f"{prefix}{connector}{item.name}/\n")
                        extension = "    " if index == len(items) - 1 else "│   "
                        print_tree(item, prefix + extension)
                    else:
                        outfile.write(f"{prefix}{connector}{item.name}\n")
            except (PermissionError, OSError):
                pass
        
        print_tree(Path(directory))
        outfile.write("```\n\n")

if __name__ == "__main__":
    directory_path = 'C:/Users/MayaMukesh/.gemini/antigravity/scratch/finance-skills-agent'
    output_file = 'myfiles/combined_python_code.txt'

    write_python_files_to_text(directory_path, output_file)
    get_project_structure(directory_path, output_file)