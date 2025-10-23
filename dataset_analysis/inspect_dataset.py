import os
from pathlib import Path
import pandas as pd


def format_size(size_bytes: int) -> str:
    """Format size in bytes to human-readable format."""
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


def check_file_details(file_path: str) -> dict:
    """Get file size and type-specific details for a file."""
    path = Path(file_path)
    size = path.stat().st_size
    details = {
        'name': path.name,
        'size': format_size(size),
        'size_bytes': size,
        'type': path.suffix,
        'details': None
    }
    
    try:
        if path.suffix == '.csv':
            df = pd.read_csv(file_path)
            details['details'] = f"Shape: {df.shape[0]:,} rows × {df.shape[1]:,} cols"
        
        elif path.suffix == '.h5':
            try:
                import h5py
                with h5py.File(file_path, 'r') as f:
                    keys = list(f.keys())
                    details['details'] = f"HDF5 with {len(keys)} top-level key(s): {', '.join(keys[:5])}"
                    if len(keys) > 5:
                        details['details'] += f" ... (+{len(keys)-5} more)"
            except ImportError:
                details['details'] = "HDF5 file (h5py not installed)"
        
        elif path.suffix == '.h5ad':
            try:
                import anndata
                adata = anndata.read_h5ad(file_path)
                details['details'] = f"AnnData: {adata.shape[0]:,} obs × {adata.shape[1]:,} vars"
            except ImportError:
                details['details'] = "AnnData file (anndata not installed)"
        
        elif path.suffix == '.pt':
            try:
                import torch
                data = torch.load(file_path, map_location='cpu', weights_only=False)
                if isinstance(data, torch.Tensor):
                    details['details'] = f"PyTorch Tensor: {tuple(data.shape)}"
                elif isinstance(data, dict):
                    details['details'] = f"PyTorch dict with keys: {', '.join(list(data.keys())[:5])}"
                else:
                    details['details'] = f"PyTorch object: {type(data).__name__}"
            except ImportError:
                details['details'] = "PyTorch file (torch not installed)"
        
        elif path.suffix == '.toml':
            try:
                import tomli
                with open(file_path, 'rb') as f:
                    data = tomli.load(f)
                details['details'] = f"TOML config with {len(data)} section(s)"
            except ImportError:
                details['details'] = "TOML config file"
        
        else:
            details['details'] = f"Other file type: {path.suffix or 'no extension'}"
    
    except Exception as e:
        details['details'] = f"Error reading: {str(e)[:50]}"
    
    return details


def scan_directory(directory_path: str):
    """Scan directory and print details for all files."""
    directory = Path(directory_path)
    
    if not directory.exists():
        print(f"Error: Directory not found: {directory_path}")
        return
    
    print(f"Scanning directory: {directory_path}\n")
    print("=" * 100)
    
    files = sorted(directory.iterdir(), key=lambda x: x.name)
    
    for file_path in files:
        if file_path.is_file():
            details = check_file_details(str(file_path))
            print(f"\n📄 {details['name']}")
            print(f"   Size: {details['size']}")
            if details['details']:
                print(f"   Info: {details['details']}")
    
    print("\n" + "=" * 100)
    total_size = sum(f.stat().st_size for f in files if f.is_file())
    print(f"\nTotal: {len([f for f in files if f.is_file()])} files, {format_size(total_size)}")


if __name__ == "__main__":
    dataset_path = "/insomnia001/depts/pmg/users/ea2901/projects/vcc/data"
    scan_directory(dataset_path)