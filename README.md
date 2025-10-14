# Mux Asset Manager TUI

A terminal user interface for managing Mux video assets across multiple environments. Easily list, download, and delete assets with a keyboard-driven interface.

## Features

- **Multi-Environment Support**: Manage separate Mux environments (production, staging, development, etc.)
- **In-App Environment Management**: Add, delete, and switch between environments without editing config files
- **Pagination**: Browse through all your assets with automatic pagination (100 per page)
- **Batch Operations**: Select multiple assets and perform bulk actions
- **Configurable Downloads**: Set custom download directory through settings
- **Asset Management**: Download, delete, or download & delete assets
- **Asset Details**: View status, duration, resolution, size, and creation date

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Run the application:
```bash
python mux_manager.py
```

3. **First-time setup**: The app will automatically guide you through adding your first Mux environment. You'll need:
   - Environment name (e.g., "production", "staging", "development")
   - Mux Token ID
   - Mux Token Secret

## Environment Configuration

### Multiple Environments
Each Mux environment requires its own API token pair. This allows you to:
- Separate production from development assets
- Manage different projects or clients
- Control access per environment

### Getting Mux API Credentials
1. Log in to your [Mux Dashboard](https://dashboard.mux.com)
2. Go to Settings → API Access Tokens
3. Create a new token for each environment with appropriate permissions:
   - **Video**: Read, Write (for listing and deleting assets)
   - **Data**: Read (optional, for analytics)
4. Copy the Token ID and Token Secret

### Config File Structure
The app automatically manages your `config.ini` file, but it looks like this:
```ini
[production]
token_id = your_production_token_id
token_secret = your_production_token_secret

[staging]
token_id = your_staging_token_id
token_secret = your_staging_token_secret

[settings]
download_dir = assets
```

## Usage

Run the application:
```bash
python mux_manager.py
```

### Workflow

1. **Environment Selection**: On startup, the app fetches available environments/spaces from your Mux account and presents them for selection
2. **Asset Listing**: After selecting an environment, all assets in that environment are displayed
3. **Asset Selection**: Navigate and select multiple assets using keyboard controls
4. **Perform Actions**: Execute download, delete, or download & delete operations on selected assets

### Keyboard Controls

- `↑/↓` - Navigate through assets
- `Space` - Toggle selection on current asset
- `a` - Perform action on selected assets (opens action menu)
- `e` - Change environment
- `m` - Manage environments (add/delete environments)
- `s` - Settings (change download directory)
- `n/p` - Next/Previous page
- `r` - Refresh asset list
- `q` - Quit application

### Action Menu

When you press `a` with selected assets, you can choose:
- **Download** - Download selected assets to `downloads/` folder
- **Download & Delete** - Download assets then delete from Mux
- **Delete** - Delete assets from Mux without downloading
- **Cancel** - Return to main view

### Downloaded Files

Downloaded assets are saved to your configured download directory (default: `assets/`) with the naming pattern:
```
{environment_name}_{asset_id}_{timestamp}.mp4
```

## Environment Management

### Adding Environments
- Press `m` to open environment management
- Click "Add New Environment" or let the app guide you on first run
- Enter environment name and Mux API credentials
- The environment is immediately available for use

### Switching Environments  
- Press `e` to switch between configured environments
- Each environment shows its own set of assets
- Selections are maintained per environment

### Deleting Environments
- Press `m` to open environment management  
- Click "Delete" next to any environment
- Confirmation is automatic - be careful!

## Requirements

- Python 3.8+
- Mux account with API access
- Terminal with Unicode support for the TUI

## Notes

- **Pagination**: The app loads 100 assets per page for optimal performance
- **Environment Isolation**: Each environment has completely separate assets (as per Mux's design)
- **Download Performance**: Large video downloads may take time depending on your connection
- **Permanent Deletion**: Deleted assets cannot be recovered - use with caution
- **Config Management**: The app automatically manages your `config.ini` file
- **Latest SDK**: Uses Mux Python SDK v5.1.0 for full API compatibility

## Troubleshooting

### "No environments found"
- The app will automatically guide you to add your first environment
- Make sure you have valid Mux API credentials

### "Failed to connect"
- Check your API credentials are correct
- Verify network connectivity
- Ensure your API token has the required permissions

### "No assets found"
- Verify you're connected to the correct environment
- Check that assets exist in that Mux environment
- Try refreshing with `r` key