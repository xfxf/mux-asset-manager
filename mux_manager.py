#!/usr/bin/env python3

import configparser
import os
import sys
import logging
from pathlib import Path
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass
from datetime import datetime
import asyncio
import httpx
import json

import mux_python
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical, ScrollableContainer
from textual.widgets import Header, Footer, Button, Static, Label, Tree, LoadingIndicator, ListView, ListItem, Input, DataTable
from textual.widgets.tree import TreeNode
from textual.binding import Binding
from textual.screen import Screen
from rich.text import Text
from rich.progress import Progress, DownloadColumn, BarColumn, TextColumn, TimeRemainingColumn

# Module-level logger (will be configured in main)
logger = logging.getLogger(__name__)


@dataclass
class MuxEnvironment:
    id: str
    name: str
    
    @property
    def display_name(self) -> str:
        return self.name


@dataclass
class MuxAsset:
    id: str
    created_at: str
    status: str
    duration: Optional[float]
    max_resolution: Optional[str]
    playback_id: Optional[str]
    download_url: Optional[str]
    size_mb: Optional[float]
    passthrough: Optional[str]
    metadata: Optional[Dict]
    is_size_estimated: bool = False
    
    @property
    def formatted_created_date(self) -> str:
        """Get formatted creation date."""
        try:
            if self.created_at.isdigit():
                # Unix timestamp
                return datetime.fromtimestamp(int(self.created_at)).strftime('%Y-%m-%d %H:%M')
            else:
                # ISO format
                return datetime.fromisoformat(self.created_at.replace('Z', '+00:00')).strftime('%Y-%m-%d %H:%M')
        except (ValueError, AttributeError):
            return "Unknown"
    
    @property
    def formatted_duration(self) -> str:
        """Get formatted duration as HH:MM:SS."""
        if not self.duration:
            return "N/A"
        
        total_seconds = int(self.duration)
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        
        if hours > 0:
            return f"{hours:d}:{minutes:02d}:{seconds:02d}"
        else:
            return f"{minutes:d}:{seconds:02d}"
    
    @property
    def formatted_size(self) -> str:
        """Get formatted file size with estimation indicator."""
        if not self.size_mb:
            return "N/A"
        
        if self.size_mb >= 1024:
            size_str = f"{self.size_mb/1024:.1f} GB"
        else:
            size_str = f"{self.size_mb:.1f} MB"
        
        # Add estimation indicator if size was estimated
        if self.is_size_estimated:
            size_str += " [yellow]*[/yellow]"
        
        return size_str
    
    @property
    def asset_name(self) -> str:
        """Get asset name from passthrough or use asset ID."""
        if self.passthrough:
            try:
                passthrough_data = json.loads(self.passthrough)
                if isinstance(passthrough_data, dict) and 'name' in passthrough_data:
                    return passthrough_data['name']
            except:
                pass
        return f"Asset {self.id[:8]}..."


class MuxClient:
    def __init__(self, token_id: str, token_secret: str, environment_name: str):
        configuration = mux_python.Configuration()
        configuration.username = token_id
        configuration.password = token_secret
        
        api_client = mux_python.ApiClient(configuration)
        self.assets_api = mux_python.AssetsApi(api_client)
        self.environment_name = environment_name
        self.token_id = token_id
        self.token_secret = token_secret
    
    async def get_environment_info(self) -> Optional[str]:
        """Get environment name from Mux API whoami endpoint."""
        try:
            import httpx
            import base64
            
            # Create basic auth header
            credentials = f"{self.token_id}:{self.token_secret}"
            auth_header = base64.b64encode(credentials.encode()).decode()
            
            logger.debug("Calling Mux whoami API...")
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    "https://api.mux.com/system/v1/whoami",
                    headers={"Authorization": f"Basic {auth_header}"}
                )
                
                logger.debug(f"API response status: {response.status_code}")
                if response.status_code == 200:
                    data = response.json()
                    logger.debug(f"API response data: {data}")
                    env_name = data.get("data", {}).get("environment_name")
                    logger.debug(f"Extracted environment_name: {env_name}")
                    return env_name or self.environment_name
                else:
                    logger.error(f"Failed to get environment info: {response.status_code}")
                    logger.error(f"Response: {response.text}")
                    return self.environment_name
        except Exception as e:
            logger.error(f"Error getting environment info: {e}")
            return self.environment_name
    
    def create_static_rendition(self, asset_id: str) -> bool:
        """Create a static rendition for an asset to enable downloads."""
        try:
            import httpx
            import base64
            
            # Create basic auth header
            credentials = f"{self.token_id}:{self.token_secret}"
            auth_header = base64.b64encode(credentials.encode()).decode()
            
            # Use httpx for synchronous request since this is called in executor
            with httpx.Client() as client:
                response = client.post(
                    f"https://api.mux.com/video/v1/assets/{asset_id}/static-renditions",
                    headers={"Authorization": f"Basic {auth_header}"},
                    json={"resolution": "highest"}
                )
                
                logger.debug(f"Create static rendition response: {response.status_code}")
                if response.status_code in [200, 201]:
                    logger.debug(f"Static rendition created for asset {asset_id}")
                    return True
                else:
                    logger.debug(f"Failed to create static rendition: {response.text}")
                    return False
        except Exception as e:
            logger.debug(f"Exception creating static rendition: {str(e)}")
            return False
        
    def list_assets_page(self, page: int = 1, limit: int = 100, environment_id: Optional[str] = None) -> Tuple[List[MuxAsset], bool]:
        """
        List a page of assets.
        Returns: (list of assets, has_more_pages)
        """
        try:
            # Use the correct SDK API call
            logger.debug(f"Requesting page {page} with limit {limit}")
            response = self.assets_api.list_assets(limit=limit, page=page)
            logger.debug(f"Received {len(response.data)} assets")
            assets = []
            
            for asset in response.data:
                playback_id = None
                if asset.playback_ids and len(asset.playback_ids) > 0:
                    playback_id = asset.playback_ids[0].id
                
                download_url = None
                size_mb = None
                is_size_estimated = False
                
                # Try multiple methods to get file size and download URL
                # Method 1: Check master object (public field)
                if asset.master and asset.master.url:
                    download_url = asset.master.url
                    if hasattr(asset.master, 'size') and asset.master.size:
                        size_mb = asset.master.size / (1024 * 1024)  # Convert bytes to MB
                
                # Method 2: Check _master object (private field)
                elif hasattr(asset, '_master') and asset._master and hasattr(asset._master, 'url'):
                    download_url = asset._master.url
                    if hasattr(asset._master, 'size') and asset._master.size:
                        size_mb = asset._master.size / (1024 * 1024)
                
                # Method 3: Check static renditions for file sizes
                if size_mb is None:
                    static_renditions = None
                    if hasattr(asset, 'static_renditions') and asset.static_renditions:
                        static_renditions = asset.static_renditions
                    elif hasattr(asset, '_static_renditions') and asset._static_renditions:
                        static_renditions = asset._static_renditions
                    
                    if static_renditions and hasattr(static_renditions, 'files') and static_renditions.files:
                        # Use the largest file as the main file size
                        largest_file_size = 0
                        for file_obj in static_renditions.files:
                            if hasattr(file_obj, 'filesize') and file_obj.filesize:
                                try:
                                    # Convert to int in case it's a string
                                    filesize = int(file_obj.filesize) if isinstance(file_obj.filesize, str) else file_obj.filesize
                                    largest_file_size = max(largest_file_size, filesize)
                                except (ValueError, TypeError):
                                    # Skip invalid filesize values
                                    continue
                        
                        if largest_file_size > 0:
                            size_mb = largest_file_size / (1024 * 1024)
                
                # Method 4: Check if there's size info directly on the asset (fallback)
                if size_mb is None and hasattr(asset, 'size') and asset.size:
                    size_mb = asset.size / (1024 * 1024)
                
                # Method 5: Estimate size based on duration and resolution if no exact size available
                if size_mb is None and asset.duration:
                    is_size_estimated = True
                    # Get resolution from tracks to estimate bitrate
                    max_height = 0
                    if asset.tracks:
                        for track in asset.tracks:
                            if hasattr(track, 'max_height') and track.max_height:
                                try:
                                    # Convert to int in case it's a string
                                    height = int(track.max_height) if isinstance(track.max_height, str) else track.max_height
                                    max_height = max(max_height, height)
                                except (ValueError, TypeError):
                                    # Skip invalid height values
                                    continue
                    
                    # Estimate bitrate based on resolution (rough estimates)
                    if max_height >= 2160:  # 4K
                        estimated_bitrate_mbps = 25  # 25 Mbps for 4K
                    elif max_height >= 1440:  # 1440p
                        estimated_bitrate_mbps = 16  # 16 Mbps for 1440p
                    elif max_height >= 1080:  # 1080p
                        estimated_bitrate_mbps = 8   # 8 Mbps for 1080p
                    elif max_height >= 720:   # 720p
                        estimated_bitrate_mbps = 5   # 5 Mbps for 720p
                    elif max_height >= 480:   # 480p
                        estimated_bitrate_mbps = 2.5 # 2.5 Mbps for 480p
                    else:
                        estimated_bitrate_mbps = 1   # 1 Mbps for lower res
                    
                    # Calculate estimated size: duration (seconds) * bitrate (Mbps) * 0.125 (MB/s per Mbps)
                    size_mb = asset.duration * estimated_bitrate_mbps * 0.125
                
                max_resolution = None
                if asset.tracks:
                    for track in asset.tracks:
                        if track.type == 'video' and track.max_height:
                            try:
                                # Ensure we have a valid height value for display
                                height = int(track.max_height) if isinstance(track.max_height, str) else track.max_height
                                max_resolution = f"{height}p"
                                break
                            except (ValueError, TypeError):
                                # Skip invalid height values
                                continue
                
                # Extract metadata if available
                metadata = {}
                if hasattr(asset, 'passthrough'):
                    passthrough = asset.passthrough
                else:
                    passthrough = None
                    
                # Ensure duration is a float if it exists
                duration = None
                if asset.duration:
                    try:
                        duration = float(asset.duration) if isinstance(asset.duration, str) else asset.duration
                    except (ValueError, TypeError):
                        duration = None
                
                assets.append(MuxAsset(
                    id=asset.id,
                    created_at=asset.created_at,
                    status=asset.status,
                    duration=duration,
                    max_resolution=max_resolution,
                    playback_id=playback_id,
                    download_url=download_url,
                    size_mb=size_mb,
                    passthrough=passthrough,
                    metadata=metadata,
                    is_size_estimated=is_size_estimated
                ))
            
            # Check if there are more pages
            # If we get exactly the limit requested, there might be more
            # If we get less than requested, we're on the last page
            has_more = len(response.data) == limit
            
            return assets, has_more
        except Exception as e:
            raise Exception(f"Failed to list assets: {str(e)}")
    
    def delete_asset(self, asset_id: str) -> bool:
        try:
            self.assets_api.delete_asset(asset_id)
            return True
        except Exception as e:
            raise Exception(f"Failed to delete asset {asset_id}: {str(e)}")
    
    def get_download_url(self, asset_id: str) -> Optional[str]:
        try:
            response = self.assets_api.get_asset(asset_id)
            asset = response.data
            
            logger.debug(f"Getting download URL for asset {asset_id}")
            logger.debug(f"Asset status: {asset.status}")
            
            # For Mux, we need to check if the asset has a master and is ready
            if hasattr(asset, 'master') and asset.master:
                logger.debug(f"Asset has master: {dir(asset.master)}")
                if hasattr(asset.master, 'url') and asset.master.url:
                    logger.debug(f"Master URL: {asset.master.url}")
                    return asset.master.url
                else:
                    logger.debug(f"Master has no URL")
            
            # Check for static renditions for downloading
            if hasattr(asset, 'static_renditions') and asset.static_renditions:
                logger.debug(f"Asset has static_renditions: {asset.static_renditions}")
                if hasattr(asset.static_renditions, 'files') and asset.static_renditions.files:
                    # Use the highest quality static rendition
                    for file_obj in asset.static_renditions.files:
                        if hasattr(file_obj, 'name') and 'highest' in file_obj.name:
                            if hasattr(asset, 'playback_ids') and asset.playback_ids:
                                playback_id = asset.playback_ids[0].id
                                return f"https://stream.mux.com/{playback_id}/highest.mp4"
            
            # If no static renditions, try to create them
            if hasattr(asset, 'playback_ids') and asset.playback_ids and len(asset.playback_ids) > 0:
                playback_id = asset.playback_ids[0].id
                logger.debug(f"No static renditions found, attempting to create them for asset {asset_id}")
                
                # Try to create static rendition
                if self.create_static_rendition(asset_id):
                    logger.debug(f"Static rendition creation initiated for {asset_id}")
                    # Note: Static renditions take time to process, so this may still fail initially
                    return f"https://stream.mux.com/{playback_id}/highest.mp4"
                else:
                    logger.debug(f"Failed to create static rendition, trying anyway: {playback_id}")
                    # Still try the download URL in case it was created previously
                    return f"https://stream.mux.com/{playback_id}/highest.mp4"
            
            logger.debug(f"No download URL available for asset {asset_id}")
            return None
        except Exception as e:
            logger.debug(f"Exception getting download URL: {str(e)}")
            raise Exception(f"Failed to get download URL: {str(e)}")


class EnvironmentScreen(Screen):
    """Screen for selecting an environment."""
    
    def __init__(self, environments: List[MuxEnvironment]):
        super().__init__()
        self.environments = environments
        self.selected_environment = None
    
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static("Select an Environment:", classes="title"),
            ListView(
                *[ListItem(Label(env.display_name), id=f"env-{env.id}") for env in self.environments],
                id="env-list"
            ),
            id="env-container"
        )
        yield Footer()
    
    @on(ListView.Selected)
    def on_list_selected(self, event: ListView.Selected):
        # Extract environment ID from the selected item
        if event.item and event.item.id:
            env_id = event.item.id.replace("env-", "")
            self.selected_environment = next(e for e in self.environments if e.id == env_id)
            self.dismiss(self.selected_environment)


class AddEnvironmentScreen(Screen):
    """Screen for adding a new environment."""
    
    def __init__(self):
        super().__init__()
        self.token_id = ""
        self.token_secret = ""
    
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static("Add New Environment", classes="title"),
            Static("\nMux Token ID:"),
            Input(
                placeholder="Enter your Mux Token ID",
                id="token-id-input"
            ),
            Static("\nMux Token Secret:"),
            Input(
                placeholder="Enter your Mux Token Secret",
                password=True,
                id="token-secret-input"
            ),
            Static("[dim]Get credentials from: https://dashboard.mux.com/settings/access-tokens[/dim]"),
            Static("[dim]Environment name will be auto-detected from the API[/dim]"),
            Horizontal(
                Button("Add Environment", id="add-env", variant="primary"),
                Button("Cancel", id="cancel-add-env"),
                id="add-env-buttons"
            ),
            id="add-env-container"
        )
        yield Footer()
    
    @on(Input.Changed, "#token-id-input")
    def on_token_id_changed(self, event: Input.Changed):
        self.token_id = event.value.strip()
    
    @on(Input.Changed, "#token-secret-input")
    def on_token_secret_changed(self, event: Input.Changed):
        self.token_secret = event.value.strip()
    
    @on(Button.Pressed, "#add-env")
    def on_add_environment(self):
        # Validate inputs
        if not self.token_id or not self.token_secret:
            self._show_error("Both Token ID and Token Secret are required")
            return
        
        result = {
            'token_id': self.token_id,
            'token_secret': self.token_secret
        }
        self.dismiss(result)
    
    @on(Button.Pressed, "#cancel-add-env")
    def on_cancel(self):
        self.dismiss(None)
    
    def _show_error(self, message: str):
        container = self.query_one("#add-env-container", Container)
        # Remove any existing error messages
        for child in container.children:
            if hasattr(child, 'id') and child.id == 'error-msg':
                child.remove()
        
        error_msg = Static(f"[red]{message}[/red]", id='error-msg')
        container.mount(error_msg, before="#add-env-buttons")


class ManageEnvironmentsScreen(Screen):
    """Screen for managing environments."""
    
    def __init__(self, environments: List[MuxEnvironment]):
        super().__init__()
        self.environments = environments
    
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static("Manage Environments", classes="title"),
            Static(f"\nConfigured Environments ({len(self.environments)}):"),
            ScrollableContainer(
                *[
                    Horizontal(
                        Static(f"• {env.name}", classes="env-item"),
                        Button("Select", id=f"select-{env.id}", variant="success"),
                        Button("Delete", id=f"delete-{env.id}", variant="error"),
                        classes="env-row"
                    ) for env in self.environments
                ],
                id="env-list-container"
            ),
            Horizontal(
                Button("Add New Environment", id="add-new-env", variant="primary"),
                Button("Done", id="done-manage"),
                id="manage-buttons"
            ),
            id="manage-container"
        )
        yield Footer()
    
    @on(Button.Pressed, "#add-new-env")
    async def on_add_new_environment(self):
        result = await self.app.push_screen_wait(AddEnvironmentScreen())
        if result:
            # Handle the add operation directly in this screen
            env_name = self.app._add_environment(result["token_id"], result["token_secret"])
            if env_name:
                # Reload config and environments
                self.app.config = self.app._load_config()
                self.app.environments = self.app._load_environments()
                
                # Create client for the new environment and get real name from API
                env = next((e for e in self.app.environments if e.id == env_name), None)
                if env:
                    try:
                        # Test connection and get real environment name
                        temp_client = self.app._create_client_for_environment(env)
                        real_name = await temp_client.get_environment_info()
                        if real_name and real_name != env.name:
                            env.name = real_name
                            # Save the real name to config
                            self.app._save_environment_display_name(env.id, real_name)
                            # Reload environments with updated names
                            self.app.environments = self.app._load_environments()
                    except Exception as e:
                        print(f"Failed to get environment name: {e}")
                
                self.environments = self.app.environments
                
                # Refresh the display
                self._refresh_environment_list()
                
                # Auto-select the new environment
                env = next((e for e in self.environments if e.id == env_name), None)
                if env:
                    self.dismiss({"action": "select", "data": env})
            else:
                # Show error in the screen
                self._show_error("Failed to add environment")
    
    @on(Button.Pressed, "#done-manage")
    def on_done(self):
        self.dismiss(None)
    
    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id and event.button.id.startswith("select-"):
            env_id = event.button.id.replace("select-", "")
            env = next((e for e in self.environments if e.id == env_id), None)
            if env:
                self.dismiss({"action": "select", "data": env})
        elif event.button.id and event.button.id.startswith("delete-"):
            env_id = event.button.id.replace("delete-", "")
            env = next((e for e in self.environments if e.id == env_id), None)
            if env:
                # Handle the delete operation directly in this screen
                success = self.app._delete_environment(env_id)
                if success:
                    # Reload config and environments
                    self.app.config = self.app._load_config()
                    self.app.environments = self.app._load_environments()
                    self.environments = self.app.environments
                    
                    # Refresh the display
                    self._refresh_environment_list()
                    
                    # If the deleted environment was the current one, clear it
                    if self.app.current_environment and self.app.current_environment.id == env_id:
                        self.app.current_environment = None
                        self.app.current_client = None
                        self.app.all_assets = []
                        self.app.selected_assets.clear()
                else:
                    # Show error in the screen
                    self._show_error(f"Failed to delete environment '{env.name}'")
    
    def _refresh_environment_list(self):
        """Refresh the environment list display."""
        # Get the container that holds the environment list
        container = self.query_one("#env-list-container", ScrollableContainer)
        
        # Clear existing environment items
        container.remove_children()
        
        # Add updated environment items
        for env in self.environments:
            env_row = Horizontal(
                Static(f"• {env.name}", classes="env-item"),
                Button("Select", id=f"select-{env.id}", variant="success"),
                Button("Delete", id=f"delete-{env.id}", variant="error"),
                classes="env-row"
            )
            container.mount(env_row)
        
        # Update the counter
        title = self.query_one("#manage-container", Container).children[1]  # The Static with the count
        title.update(f"\nConfigured Environments ({len(self.environments)}):")
    
    def _show_error(self, message: str):
        """Show an error message in the screen."""
        # You could implement this to show a temporary error message
        # For now, we'll just update the status or add a temporary message
        pass


class SettingsScreen(Screen):
    """Screen for configuring application settings."""
    
    def __init__(self, current_download_dir: str):
        super().__init__()
        self.current_download_dir = current_download_dir
        self.new_download_dir = current_download_dir
    
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static("Application Settings", classes="title"),
            Static("\nDownload Directory:"),
            Input(
                value=self.current_download_dir,
                placeholder="Enter download directory path",
                id="download-dir-input"
            ),
            Static("[dim]Enter a relative or absolute path for downloads[/dim]"),
            Static(f"\nCurrent directory: {Path(self.current_download_dir).absolute()}"),
            Horizontal(
                Button("Save", id="save-settings", variant="primary"),
                Button("Cancel", id="cancel-settings"),
                id="settings-buttons"
            ),
            id="settings-container"
        )
        yield Footer()
    
    @on(Input.Changed, "#download-dir-input")
    def on_input_changed(self, event: Input.Changed):
        self.new_download_dir = event.value
    
    @on(Button.Pressed, "#save-settings")
    def on_save(self):
        # Validate the directory path
        path = Path(self.new_download_dir)
        if not path.is_absolute():
            path = Path.cwd() / path
        
        # Create directory if it doesn't exist
        try:
            path.mkdir(parents=True, exist_ok=True)
            self.dismiss(self.new_download_dir)
        except Exception as e:
            # Show error but don't dismiss
            container = self.query_one("#settings-container", Container)
            error_msg = Static(f"[red]Error creating directory: {e}[/red]")
            container.mount(error_msg)
    
    @on(Button.Pressed, "#cancel-settings")
    def on_cancel(self):
        self.dismiss(None)


class ProgressModal(Screen):
    """Modal dialog for showing download progress."""
    
    CSS = """
    ProgressModal {
        align: center middle;
    }
    
    #progress-modal {
        width: 50;
        height: 15;
        border: solid $primary;
        background: $surface;
        padding: 1;
    }
    
    .modal-title {
        color: $primary;
        text-style: bold;
        text-align: center;
        margin-bottom: 1;
    }
    
    .progress-line {
        margin: 0 0 1 0;
    }
    
    .progress-buttons {
        align: center middle;
        margin-top: 1;
    }
    """
    
    def __init__(self, assets: List[MuxAsset], action: str, download_dir: str):
        super().__init__()
        self.assets = assets
        self.action = action
        self.download_dir = download_dir
        self.completed = 0
        self.total = len(assets)
        self.current_asset = None
        self.cancelled = False
    
    def compose(self) -> ComposeResult:
        action_text = {
            "download": "Downloading",
            "delete": "Deleting", 
            "download_delete": "Downloading & Deleting"
        }.get(self.action, "Processing")
        
        yield Container(
            Static(f"{action_text} Assets", classes="modal-title"),
            Static(f"Processing {self.total} asset(s)...", id="progress-summary", classes="progress-line"),
            Static("", id="current-asset", classes="progress-line"),
            Static(f"Overall: 0/{self.total}", id="overall-progress", classes="progress-line"),
            Static("File: 0%", id="file-progress", classes="progress-line"),
            Button("Cancel", id="cancel-progress", variant="error", classes="progress-buttons"),
            id="progress-modal"
        )
    
    def update_progress(self, completed: int, total: int, current_asset: str = "", file_progress: int = 0, downloaded_mb: float = 0, total_mb: float = 0):
        """Update the progress display."""
        self.completed = completed
        
        # Update overall progress (without percentage, just counter)
        overall_progress = self.query_one("#overall-progress", Static)
        overall_progress.update(f"Overall: {completed}/{total}")
        
        # Update current asset
        if current_asset:
            current_asset_widget = self.query_one("#current-asset", Static)
            current_asset_widget.update(f"Current: {current_asset}")
        
        # Update file progress with MB information
        file_progress_widget = self.query_one("#file-progress", Static)
        if total_mb > 0:
            file_progress_widget.update(f"File: {file_progress}% ({downloaded_mb:.1f}/{total_mb:.1f} MB)")
        else:
            file_progress_widget.update(f"File: {file_progress}%")
        
        # Force screen refresh to show updates immediately
        self.refresh()
    
    @on(Button.Pressed, "#cancel-progress")
    def on_cancel(self):
        self.cancelled = True
        self.dismiss({"cancelled": True})


class ProgressScreen(Screen):
    """Screen for showing download progress."""
    
    def __init__(self, assets: List[MuxAsset], action: str, download_dir: str):
        super().__init__()
        self.assets = assets
        self.action = action
        self.download_dir = download_dir
        self.completed = 0
        self.total = len(assets)
        self.current_asset = None
        self.cancelled = False
    
    def compose(self) -> ComposeResult:
        yield Header()
        
        action_text = {
            "download": "Downloading",
            "delete": "Deleting", 
            "download_delete": "Downloading & Deleting"
        }.get(self.action, "Processing")
        
        yield Container(
            Static(f"{action_text} Assets", classes="title"),
            Static(f"Processing {self.total} asset(s)...", id="progress-summary"),
            Static("", id="current-asset"),
            Container(
                Static("Overall Progress:", classes="progress-label"),
                Static("0%", id="overall-progress"),
                classes="progress-container"
            ),
            Container(
                Static("Current File:", classes="progress-label"),
                Static("0%", id="file-progress"),
                classes="progress-container"
            ),
            Horizontal(
                Button("Cancel", id="cancel-progress", variant="error"),
                classes="progress-buttons"
            ),
            id="progress-container"
        )
        yield Footer()
    
    def update_progress(self, completed: int, total: int, current_asset: str = "", file_progress: int = 0):
        """Update the progress display."""
        self.completed = completed
        
        # Update overall progress
        overall_percent = int((completed / total) * 100) if total > 0 else 0
        overall_progress = self.query_one("#overall-progress", Static)
        overall_progress.update(f"{overall_percent}% ({completed}/{total})")
        
        # Update current asset
        if current_asset:
            current_asset_widget = self.query_one("#current-asset", Static)
            current_asset_widget.update(f"Current: {current_asset}")
        
        # Update file progress
        file_progress_widget = self.query_one("#file-progress", Static)
        file_progress_widget.update(f"{file_progress}%")
    
    @on(Button.Pressed, "#cancel-progress")
    def on_cancel(self):
        self.cancelled = True
        self.dismiss({"cancelled": True})


class ActionScreen(Screen):
    def __init__(self, selected_assets: List[MuxAsset], environment_name: str):
        super().__init__()
        self.selected_assets = selected_assets
        self.environment_name = environment_name
        self.action = None
        
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static(f"Selected Assets in {self.environment_name}:", classes="title"),
            ScrollableContainer(
                Static(self._format_selected()),
                id="selected-list"
            ),
            Static("\nChoose an action:", classes="title"),
            Horizontal(
                Button("Download", id="download", variant="primary"),
                Button("Download & Delete", id="download-delete", variant="warning"),
                Button("Delete", id="delete", variant="error"),
                Button("Cancel", id="cancel"),
                id="action-buttons"
            ),
            id="action-container"
        )
        yield Footer()
    
    def _format_selected(self) -> str:
        lines = []
        for asset in self.selected_assets:
            lines.append(f"  - {asset.asset_name}")
        return "\n".join(lines) if lines else "No assets selected"
    
    @on(Button.Pressed, "#download")
    def on_download(self):
        self.action = "download"
        self.dismiss(self.action)
    
    @on(Button.Pressed, "#download-delete")
    def on_download_delete(self):
        self.action = "download_delete"
        self.dismiss(self.action)
    
    @on(Button.Pressed, "#delete")
    def on_delete(self):
        self.action = "delete"
        self.dismiss(self.action)
    
    @on(Button.Pressed, "#cancel")
    def on_cancel(self):
        self.dismiss(None)


class MuxManagerApp(App):
    CSS = """
    #asset-table {
        height: 1fr;
        border: solid green;
    }
    
    .env-header {
        height: 3;
        text-align: center;
        text-style: bold;
        color: cyan;
        background: $surface-lighten-1;
    }
    
    #env-container {
        align: center middle;
        padding: 2;
    }
    
    #env-list {
        height: 20;
        border: solid blue;
        margin: 1;
        width: 60;
    }
    
    #settings-container {
        align: center middle;
        padding: 2;
        width: 80;
    }
    
    #settings-buttons {
        margin-top: 2;
        align: center middle;
        width: auto;
        height: 3;
    }
    
    #settings-buttons Button {
        margin: 0 1;
    }
    
    #download-dir-input {
        width: 100%;
        margin: 1 0;
    }
    
    #add-env-container {
        align: center middle;
        padding: 2;
        width: 80;
    }
    
    #add-env-buttons {
        margin-top: 2;
        align: center middle;
        width: auto;
        height: 3;
    }
    
    #add-env-buttons Button {
        margin: 0 1;
    }
    
    #add-env-container Input {
        width: 100%;
        margin: 1 0;
    }
    
    #manage-container {
        align: center middle;
        padding: 2;
        width: 80;
    }
    
    #env-list-container {
        height: 15;
        border: solid blue;
        margin: 1 0;
    }
    
    .env-row {
        width: 100%;
        height: 3;
        align: left middle;
        padding: 0 1;
    }
    
    .env-item {
        width: 1fr;
    }
    
    #manage-buttons {
        margin-top: 2;
        align: center middle;
        width: auto;
        height: 3;
    }
    
    #manage-buttons Button {
        margin: 0 1;
    }
    
    #action-container {
        align: center middle;
        padding: 2;
    }
    
    #selected-list {
        height: 20;
        border: solid blue;
        margin: 1;
    }
    
    #action-buttons {
        margin-top: 2;
        align: center middle;
        width: auto;
        height: 3;
    }
    
    #action-buttons Button {
        margin: 0 1;
    }
    
    .title {
        text-style: bold;
        color: cyan;
    }
    
    #status-bar {
        dock: bottom;
        height: 3;
        border-top: solid green;
        padding: 1;
    }
    
    #page-nav {
        dock: bottom;
        height: 3;
        align: center middle;
        padding: 0 2;
    }
    
    #page-nav Button {
        margin: 0 1;
    }
    
    LoadingIndicator {
        background: transparent;
    }
    
    .page-indicator {
        margin: 0 2;
        color: yellow;
    }
    
    .progress-container {
        margin: 1 0;
        padding: 1;
        border: solid green;
    }
    
    .progress-label {
        color: cyan;
        text-style: bold;
    }
    
    .progress-buttons {
        margin: 2 0;
        align: center middle;
    }
    """
    
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("space", "toggle_selection", "Toggle Selection"),
        Binding("a", "perform_action", "Action"),
        Binding("m", "manage_environments", "Manage Environments"),
        Binding("s", "open_settings", "Settings"),
        Binding("r", "refresh", "Refresh"),
        Binding("n", "next_page", "Next Page"),
        Binding("p", "prev_page", "Previous Page"),
    ]
    
    def __init__(self):
        super().__init__()
        self.config = self._load_config()
        
        # Load available environments from config
        print("Loading environments from config...")
        self.environments = self._load_environments()
        
        if not self.environments:
            print("No environments found. You'll be prompted to add one...")
        
        print(f"Found {len(self.environments)} environment(s): {', '.join([e.name for e in self.environments])}")
        
        self.current_environment = None
        self.current_client = None
        self.all_assets = []  # All assets across all pages
        self.selected_assets = set()
        self.current_page = 1
        self.has_more_pages = False
        self.page_size = 100  # Request 100, but Mux may limit to less
        
        # Load download directory setting
        self.download_dir = self.config.get('settings', 'download_dir', fallback='assets')
    
    async def _update_environment_name(self):
        """Update the current environment name from the API."""
        logger.debug(f"_update_environment_name called. client={bool(self.current_client)}, env={self.current_environment.name if self.current_environment else None}")
        
        if self.current_client and self.current_environment:
            try:
                logger.debug(f"About to call get_environment_info for {self.current_environment.name}")
                
                real_name = await self.current_client.get_environment_info()
                
                logger.debug(f"get_environment_info returned: {real_name}")
                
                if real_name and real_name != self.current_environment.name:
                    old_name = self.current_environment.name
                    self.current_environment.name = real_name
                    
                    # Save the real name to config file
                    self._save_environment_display_name(self.current_environment.id, real_name)
                    
                    # Update header display
                    env_header = self.query_one("#env-header", Static)
                    env_header.update(f"Environment: {real_name}")
                    
                    logger.info(f"Updated environment name from '{old_name}' to '{real_name}'")
                elif real_name:
                    logger.debug(f"Environment name unchanged: {real_name}")
            except Exception as e:
                logger.error(f"Failed to get environment name: {e}")
    
    def _save_environment_display_name(self, env_id: str, display_name: str):
        """Save the display name for an environment to the config file."""
        config_path = Path("config.ini")
        
        try:
            # Read current config
            config = configparser.ConfigParser()
            config.read(config_path)
            
            if config.has_section(env_id):
                config.set(env_id, 'display_name', display_name)
                
                # Write back to file
                with open(config_path, 'w') as f:
                    config.write(f)
        except Exception as e:
            print(f"Failed to save environment display name: {e}")
    
    def _load_environments(self) -> List[MuxEnvironment]:
        """Load environments from config file."""
        environments = []
        
        # Look for environment sections (anything that's not 'settings')
        for section_name in self.config.sections():
            if section_name == 'settings':
                continue
                
            if (self.config.has_option(section_name, 'token_id') and 
                self.config.has_option(section_name, 'token_secret')):
                
                token_id = self.config.get(section_name, 'token_id')
                token_secret = self.config.get(section_name, 'token_secret')
                
                # Skip if still has placeholder values
                if 'your_' in token_id.lower() or 'your_' in token_secret.lower():
                    continue
                
                # Use display name if available, otherwise use section name
                display_name = self.config.get(section_name, 'display_name', fallback=section_name.title())
                
                environments.append(MuxEnvironment(
                    id=section_name,
                    name=display_name
                ))
        
        return environments
    
    def _create_client_for_environment(self, environment: MuxEnvironment) -> MuxClient:
        """Create a Mux client for the specified environment."""
        token_id = self.config.get(environment.id, 'token_id')
        token_secret = self.config.get(environment.id, 'token_secret')
        
        try:
            print(f"Connecting to Mux {environment.name} environment...")
            client = MuxClient(token_id, token_secret, environment.name)
            print(f"Connected to {environment.name} successfully!")
            return client
        except Exception as e:
            print(f"ERROR: Failed to connect to {environment.name}: {e}")
            raise
    
    def _load_config(self) -> configparser.ConfigParser:
        config = configparser.ConfigParser()
        config_path = Path("config.ini")
        
        # This shouldn't happen as we check in main, but just in case
        if not config_path.exists():
            raise FileNotFoundError("config.ini not found! Please copy config.ini.template and add your API keys.")
        
        config.read(config_path)
        
        # Create settings section if it doesn't exist
        if not config.has_section('settings'):
            config.add_section('settings')
            config.set('settings', 'download_dir', 'assets')
        
        return config
    
    def compose(self) -> ComposeResult:
        yield Header()
        yield Container(
            Static("Loading...", id="env-header", classes="env-header"),
            DataTable(id="asset-table", cursor_type="row"),
            Horizontal(
                Button("← Previous", id="prev-btn", disabled=True),
                Static("Page 1", classes="page-indicator", id="page-info"),
                Button("Next →", id="next-btn", disabled=True),
                id="page-nav"
            ),
            Static("Loading environments...", id="status-bar")
        )
        yield Footer()
    
    async def on_mount(self):
        # Set up DataTable columns
        table = self.query_one("#asset-table", DataTable)
        self.column_keys = table.add_columns(
            "Select", "Name", "Status", "Duration", "Resolution", "Size", "Created", "Asset ID"
        )
        
        # Set up initial state after mount
        if not self.environments:
            # Show a message and let user press 'm' to add environments
            env_header = self.query_one("#env-header", Static)
            env_header.update("No Environments Configured - Press 'm' to add")
            
            status = self.query_one("#status-bar", Static)
            status.update("Welcome! Press 'm' to add your first Mux environment.")
        elif len(self.environments) == 1:
            # Auto-select the single environment
            print(f"DEBUG: Auto-selecting single environment: {self.environments[0].name}")
            status = self.query_one("#status-bar", Static)
            status.update("Auto-selecting environment...")
            
            self.current_environment = self.environments[0]
            self.current_client = self._create_client_for_environment(self.environments[0])
            print(f"DEBUG: About to call _update_environment_name()")
            await self._update_environment_name()
            print(f"DEBUG: After _update_environment_name(), env name is: {self.current_environment.name}")
            await self.load_current_page()
        else:
            # Multiple environments - auto-select the first one
            logger.info(f"Auto-selecting first environment from {len(self.environments)} available: {self.environments[0].name}")
            status = self.query_one("#status-bar", Static)
            status.update("Auto-selecting first environment...")
            
            self.current_environment = self.environments[0]
            self.current_client = self._create_client_for_environment(self.environments[0])
            await self._update_environment_name()
            await self.load_current_page()
    
    async def setup_first_environment(self):
        """Guide user through setting up their first environment."""
        status = self.query_one("#status-bar", Static)
        status.update("Welcome! Let's add your first Mux environment...")
        
        # Show add environment screen
        result = await self.push_screen_wait(AddEnvironmentScreen())
        
        if result:
            # Add the environment
            success = self._add_environment(result["name"], result["token_id"], result["token_secret"])
            if success:
                # Reload environments
                self.environments = self._load_environments()
                status.update(f"Environment '{result['name']}' added! Connecting...")
                
                # Auto-select the new environment
                env = next(e for e in self.environments if e.id == result["name"])
                self.current_environment = env
                self.current_client = self._create_client_for_environment(env)
                await self._update_environment_name()
                await self.load_current_page()
            else:
                status.update("[red]Failed to add environment. Please try again.[/red]")
                # Try again
                await self.setup_first_environment()
        else:
            # User cancelled - show a message
            status.update("Environment setup cancelled. Press 'm' to manage environments.")
            
            # Create an empty tree display
            tree = self.query_one("#asset-tree", Tree)
            tree.clear()
            tree.root.expand()
            tree.root.label = "No Environments Configured"
            tree.root.add("[dim]Press 'm' to add environments[/dim]")
    
    async def fetch_environments(self):
        status = self.query_one("#status-bar", Static)
        status.update("Fetching environments...")
        
        try:
            self.environments = await asyncio.get_event_loop().run_in_executor(
                None, self.client.list_environments
            )
            status.update(f"Found {len(self.environments)} environment(s)")
        except Exception as e:
            status.update(f"[red]Failed to fetch environments: {str(e)}[/red]")
            # Default to "All Assets" if environments can't be fetched
            self.environments = [MuxEnvironment(id="all", name="All Assets")]
    
    async def load_current_page(self):
        """Load assets for the current page."""
        logger.debug(f"load_current_page called, env={self.current_environment.name if self.current_environment else None}")
        if not self.current_environment or not self.current_client:
            logger.debug(f"load_current_page exiting early - no env or client")
            return
        
        # Check if UI elements are ready before proceeding
        try:
            table = self.query_one("#asset-table", DataTable)
            env_header = self.query_one("#env-header", Static)
            status = self.query_one("#status-bar", Static)
            page_info = self.query_one("#page-info", Static)
            prev_btn = self.query_one("#prev-btn", Button)
            next_btn = self.query_one("#next-btn", Button)
        except Exception as e:
            logger.debug(f"UI elements not ready yet, deferring load_current_page: {e}")
            # Schedule to try again later
            self.set_timer(0.1, self.load_current_page)
            return
        
        # Update environment header
        env_header.update(f"Environment: {self.current_environment.name}")
        
        status.update(f"Loading page {self.current_page} from {self.current_environment.name}...")
        
        # Fetch assets for current page
        try:
            page_assets, self.has_more_pages = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self.current_client.list_assets_page(
                    page=self.current_page,
                    limit=self.page_size
                )
            )
            
            # Clear table and repopulate
            table.clear()
            
            # Calculate the starting index for this page
            start_idx = (self.current_page - 1) * self.page_size
            
            # Store assets with their global index
            for i, asset in enumerate(page_assets):
                global_idx = start_idx + i
                
                # Add or update asset in our all_assets list
                if global_idx < len(self.all_assets):
                    self.all_assets[global_idx] = asset
                else:
                    self.all_assets.append(asset)
                
                # Check if asset was previously selected
                selected_marker = "[✓]" if asset.id in self.selected_assets else "[ ]"
                
                # Add row to table
                table.add_row(
                    selected_marker,  # Select column
                    asset.asset_name,  # Name
                    asset.status,  # Status
                    asset.formatted_duration,  # Duration
                    asset.max_resolution or "N/A",  # Resolution
                    asset.formatted_size,  # Size
                    asset.formatted_created_date,  # Created
                    asset.id[:12] + "...",  # Asset ID (truncated)
                    key=asset.id  # Use asset ID as row key for selection
                )
            
            if not page_assets:
                table.add_row("", "No assets found", "", "", "", "", "", "")
            
            # Update pagination controls
            prev_btn.disabled = self.current_page <= 1
            next_btn.disabled = not self.has_more_pages
            
            # Update page info with better indicators
            assets_on_page = len(page_assets)
            total_loaded = len(self.all_assets)
            
            page_text = f"Page {self.current_page}"
            
            # Show current page info
            if assets_on_page > 0:
                start_idx = (self.current_page - 1) * self.page_size + 1
                end_idx = start_idx + assets_on_page - 1
                page_text += f" (items {start_idx}-{end_idx})"
            
            # Indicate if there are more pages
            if self.has_more_pages:
                page_text += " → More pages available"
            elif self.current_page > 1:
                page_text += " (last page)"
            
            page_info.update(page_text)
            
            # Update status bar with helpful info
            status_msg = f"Showing {assets_on_page} assets"
            if assets_on_page > 0:
                status_msg += ". Press SPACE to select, A for actions"
                if self.has_more_pages:
                    status_msg += ", N for next page"
            status.update(status_msg)
            
        except Exception as e:
            status.update(f"[red]Failed to fetch assets: {str(e)}[/red]")
            table.clear()
            table.add_row("", f"Error: {str(e)}", "", "", "", "", "", "")
    
    async def action_refresh(self):
        """Refresh current page."""
        await self.load_current_page()
    
    async def action_next_page(self):
        """Go to next page."""
        if self.has_more_pages:
            self.current_page += 1
            await self.load_current_page()
    
    async def action_prev_page(self):
        """Go to previous page."""
        if self.current_page > 1:
            self.current_page -= 1
            await self.load_current_page()
    
    @on(Button.Pressed, "#next-btn")
    async def on_next_button(self):
        await self.action_next_page()
    
    @on(Button.Pressed, "#prev-btn")
    async def on_prev_button(self):
        await self.action_prev_page()
    
    def action_open_settings(self):
        """Open settings screen."""
        self.run_worker(self._open_settings_worker)
    
    async def _open_settings_worker(self):
        """Worker function for opening settings."""
        new_download_dir = await self.push_screen_wait(SettingsScreen(self.download_dir))
        
        if new_download_dir:
            # Update the setting
            self.download_dir = new_download_dir
            
            # Save to config file
            self._save_download_dir_setting(new_download_dir)
            
            status = self.query_one("#status-bar", Static)
            status.update(f"Download directory updated: {new_download_dir}")
    
    def action_manage_environments(self):
        """Open environment management screen."""
        self.run_worker(self._manage_environments_worker)
    
    async def _manage_environments_worker(self):
        """Worker function for managing environments."""
        # Try to update environment name if we have a current environment
        if self.current_environment and self.current_client:
            print(f"DEBUG: Trying to update environment name for: {self.current_environment.name}")
            await self._update_environment_name()
            print(f"DEBUG: Environment name after update: {self.current_environment.name}")
        
        result = await self.push_screen_wait(ManageEnvironmentsScreen(self.environments))
        
        if result:
            action = result["action"]
            data = result["data"]
            
            if action == "select":
                # Change environment (operations like add/delete are now handled in the ManageEnvironmentsScreen)
                self.current_environment = data
                self.current_client = self._create_client_for_environment(data)
                self.current_page = 1
                self.all_assets = []
                self.selected_assets.clear()
                await self._update_environment_name()
                await self.load_current_page()
                status = self.query_one("#status-bar", Static)
                status.update(f"Switched to environment: {data.name}")
    
    def _generate_environment_name(self) -> str:
        """Generate a unique environment name like 'env1', 'env2', etc."""
        existing_names = {env.id for env in self.environments}
        counter = 1
        while f"env{counter}" in existing_names:
            counter += 1
        return f"env{counter}"
    
    def _add_environment(self, token_id: str, token_secret: str) -> str:
        """Add a new environment to the config file. Returns the generated name or None if failed."""
        config_path = Path("config.ini")
        
        try:
            # Generate unique environment name
            name = self._generate_environment_name()
            
            # Read current config
            config = configparser.ConfigParser()
            config.read(config_path)
            
            # Add new section
            config.add_section(name)
            config.set(name, 'token_id', token_id)
            config.set(name, 'token_secret', token_secret)
            
            # Write back to file
            with open(config_path, 'w') as f:
                config.write(f)
            
            return name
        except Exception as e:
            print(f"Error adding environment: {e}")
            return None
    
    def _delete_environment(self, env_id: str) -> bool:
        """Delete an environment from the config file."""
        config_path = Path("config.ini")
        
        try:
            # Read current config
            config = configparser.ConfigParser()
            config.read(config_path)
            
            # Remove section if it exists
            if config.has_section(env_id):
                config.remove_section(env_id)
                
                # Write back to file
                with open(config_path, 'w') as f:
                    config.write(f)
                
                return True
            
            return False
        except Exception as e:
            print(f"Error deleting environment: {e}")
            return False
    
    def _save_download_dir_setting(self, download_dir: str):
        """Save the download directory setting to config file."""
        config_path = Path("config.ini")
        
        # Read current config
        config = configparser.ConfigParser()
        config.read(config_path)
        
        # Ensure settings section exists
        if not config.has_section('settings'):
            config.add_section('settings')
        
        # Update the setting
        config.set('settings', 'download_dir', download_dir)
        
        # Write back to file
        try:
            with open(config_path, 'w') as f:
                config.write(f)
        except Exception as e:
            print(f"Warning: Could not save settings to config file: {e}")
    
    def action_toggle_selection(self):
        table = self.query_one("#asset-table", DataTable)
        
        # Get the currently highlighted row
        if table.cursor_row is not None and table.cursor_row < len(table.rows):
            # Get the row key from the DataTable's row keys
            row_keys = list(table.rows.keys())
            if table.cursor_row < len(row_keys):
                row_key = row_keys[table.cursor_row]
                
                if row_key and row_key != "no-asset":  # Make sure it's a valid asset
                    # Find the asset
                    asset = next((a for a in self.all_assets if a.id == row_key), None)
                    if asset:
                        if asset.id in self.selected_assets:
                            self.selected_assets.remove(asset.id)
                            marker = "[ ]"
                        else:
                            self.selected_assets.add(asset.id)
                            marker = "[✓]"
                        
                        # Update the table row using the column key (first column is Select)
                        select_column_key = self.column_keys[0]  # "Select" column
                        table.update_cell(row_key, select_column_key, marker)
                        
                        status = self.query_one("#status-bar", Static)
                        status.update(f"Selected {len(self.selected_assets)} asset(s) total")
    
    @on(DataTable.RowSelected)
    def on_row_selected(self, event: DataTable.RowSelected):
        """Handle row selection with Enter key or click."""
        self.action_toggle_selection()
    
    def action_perform_action(self):
        """Perform action on selected assets."""
        self.run_worker(self._perform_action_worker)
    
    async def _perform_action_worker(self):
        """Worker function for performing actions."""
        if not self.selected_assets:
            status = self.query_one("#status-bar", Static)
            status.update("[yellow]No assets selected![/yellow]")
            return
        
        # Get the actual asset objects for selected IDs from all loaded assets
        selected_asset_objects = [
            asset for asset in self.all_assets if asset.id in self.selected_assets
        ]
        
        if not selected_asset_objects:
            return
        
        env_name = self.current_environment.name if self.current_environment else "Unknown"
        action = await self.push_screen_wait(ActionScreen(selected_asset_objects, env_name))
        
        if action:
            await self.execute_action(action, selected_asset_objects)
    
    async def execute_action(self, action: str, selected_assets: List[MuxAsset]):
        download_dir = Path(self.download_dir)
        if action in ["download", "download_delete"]:
            download_dir.mkdir(parents=True, exist_ok=True)
        
        # Show progress modal
        progress_screen = ProgressModal(selected_assets, action, str(download_dir))
        await self.push_screen(progress_screen)
        
        env_name = self.current_environment.name if self.current_environment else "unknown"
        completed = 0
        total = len(selected_assets)
        
        for i, asset in enumerate(selected_assets):
            if progress_screen.cancelled:
                break
                
            try:
                progress_screen.update_progress(completed, total, asset.asset_name, 0)
                
                if action in ["download", "download_delete"]:
                    progress_screen.update_progress(completed, total, asset.asset_name, 10)
                    
                    try:
                        url = await asyncio.get_event_loop().run_in_executor(
                            None, self.current_client.get_download_url, asset.id
                        )
                        
                        progress_screen.update_progress(completed, total, asset.asset_name, 20)
                        
                        if url:
                            filename = download_dir / f"{env_name.replace(' ', '_')}_{asset.id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
                            
                            # Check if file already exists and prompt for overwrite
                            if filename.exists():
                                should_overwrite = await self._show_overwrite_dialog(str(filename))
                                
                                if not should_overwrite:
                                    # User chose not to overwrite, skip this file
                                    completed += 1
                                    progress_screen.update_progress(completed, total, f"Skipped: {asset.asset_name}", 100)
                                    continue
                            
                            try:
                                await self._download_file_with_progress(url, filename, progress_screen, completed, total, asset.asset_name)
                            except Exception as download_error:
                                progress_screen.update_progress(completed, total, f"Download failed: {asset.asset_name}", 100)
                                # Show error dialog for download failure
                                progress_screen.dismiss({"error": True})  # Close progress screen
                                await self._show_error_dialog("Download Error", f"Failed to download {asset.asset_name}:\n{str(download_error)}")
                                return  # Exit the download process
                        else:
                            progress_screen.update_progress(completed, total, f"No download URL for {asset.asset_name}", 100)
                            # Show error dialog for missing download URL
                            progress_screen.dismiss({"error": True})  # Close progress screen
                            await self._show_error_dialog("Download Error", f"No download URL available for {asset.asset_name}")
                            return  # Exit the download process
                    except Exception as e:
                        progress_screen.update_progress(completed, total, f"Error: {str(e)}", 100)
                        # Show error dialog for download failure
                        progress_screen.dismiss({"error": True})  # Close progress screen
                        await self._show_error_dialog("Download Error", f"Failed to get download URL for {asset.asset_name}:\n{str(e)}")
                        return  # Exit the download process
                
                if action in ["delete", "download_delete"]:
                    progress_screen.update_progress(completed, total, f"Deleting {asset.asset_name}...", 90)
                    await asyncio.get_event_loop().run_in_executor(
                        None, self.current_client.delete_asset, asset.id
                    )
                    self.selected_assets.discard(asset.id)
                    # Remove from all_assets list
                    self.all_assets = [a for a in self.all_assets if a.id != asset.id]
                
                completed += 1
                progress_screen.update_progress(completed, total, asset.asset_name, 100)
                    
            except Exception as e:
                progress_screen.update_progress(completed, total, f"Error: {str(e)}", 100)
                await asyncio.sleep(1)  # Show error briefly
        
        # Close progress screen
        progress_screen.dismiss({"completed": completed, "total": total, "cancelled": progress_screen.cancelled})
        
        # Refresh current page after action
        await self.load_current_page()
        status = self.query_one("#status-bar", Static)
        if progress_screen.cancelled:
            status.update(f"Action cancelled. Completed {completed}/{total} items.")
        else:
            status.update(f"Action completed! Processed {completed}/{total} items.")
    
    async def _show_error_dialog(self, title: str, message: str):
        """Show an error dialog to the user."""
        from textual.widgets import Button
        
        class ErrorDialog(Screen):
            CSS = """
            ErrorDialog {
                align: center middle;
            }
            
            #error-dialog {
                width: 60;
                height: auto;
                border: solid $error;
                background: $surface;
                padding: 2;
            }
            
            #error-dialog .title {
                color: $error;
                text-style: bold;
                text-align: center;
                margin-bottom: 1;
            }
            
            #error-dialog Static {
                text-align: center;
                margin-bottom: 1;
            }
            
            #ok-btn {
                margin: 1 auto;
                width: 10;
            }
            """
            
            def __init__(self, title: str, message: str):
                super().__init__()
                self.title = title
                self.message = message
            
            def compose(self) -> ComposeResult:
                yield Container(
                    Static(self.title, classes="title"),
                    Static(self.message),
                    Button("OK", id="ok-btn", variant="primary"),
                    id="error-dialog"
                )
            
            @on(Button.Pressed, "#ok-btn")
            def on_ok(self):
                self.dismiss()
        
        await self.push_screen_wait(ErrorDialog(title, message))
    
    async def _show_overwrite_dialog(self, filename: str) -> bool:
        """Show an overwrite confirmation dialog. Returns True if user wants to overwrite."""
        from textual.widgets import Button
        
        class OverwriteDialog(Screen):
            CSS = """
            OverwriteDialog {
                align: center middle;
            }
            
            #overwrite-dialog {
                width: 60;
                height: auto;
                border: solid $warning;
                background: $surface;
                padding: 2;
            }
            
            #overwrite-dialog .title {
                color: $warning;
                text-style: bold;
                text-align: center;
                margin-bottom: 1;
            }
            
            #overwrite-dialog Static {
                text-align: center;
                margin-bottom: 1;
            }
            
            .button-row {
                align: center middle;
                margin-top: 1;
            }
            
            .button-row Button {
                margin: 0 1;
            }
            """
            
            def __init__(self, filename: str):
                super().__init__()
                self.filename = filename
                self.result = False
            
            def compose(self) -> ComposeResult:
                yield Container(
                    Static("File Already Exists", classes="title"),
                    Static(f"The file already exists:\n{self.filename}"),
                    Static("Do you want to overwrite it?"),
                    Horizontal(
                        Button("Yes, Overwrite", id="yes-btn", variant="error"),
                        Button("No, Skip", id="no-btn", variant="primary"),
                        classes="button-row"
                    ),
                    id="overwrite-dialog"
                )
            
            @on(Button.Pressed, "#yes-btn")
            def on_yes(self):
                self.result = True
                self.dismiss(True)
            
            @on(Button.Pressed, "#no-btn")
            def on_no(self):
                self.result = False
                self.dismiss(False)
        
        result = await self.push_screen_wait(OverwriteDialog(filename))
        return result if result is not None else False
    
    async def _download_file_with_progress(self, url: str, filepath: Path, progress_screen, completed: int, total: int, asset_name: str):
        """Download file with progress updates."""
        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code == 404:
                        raise Exception(f"Download URL not found (404). The asset may not be available for download.")
                    elif response.status_code != 200:
                        raise Exception(f"Download failed with status {response.status_code}: {response.text}")
                    
                    total_size = int(response.headers.get("content-length", 0))
                    downloaded = 0
                    
                    with open(filepath, "wb") as f:
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            if progress_screen.cancelled:
                                break
                            f.write(chunk)
                            downloaded += len(chunk)
                            
                            # Update file progress
                            if total_size > 0:
                                file_progress = int((downloaded / total_size) * 80) + 20  # 20-100%
                                downloaded_mb = downloaded / (1024 * 1024)  # Convert bytes to MB
                                total_mb = total_size / (1024 * 1024)  # Convert bytes to MB
                                progress_screen.update_progress(completed, total, asset_name, file_progress, downloaded_mb, total_mb)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise Exception(f"Download URL not found (404). The asset may not be available for download.")
            else:
                raise Exception(f"HTTP error {e.response.status_code}: {e.response.text}")
        except Exception as e:
            raise Exception(f"Download failed: {str(e)}")
    
    async def _download_file(self, url: str, filepath: Path):
        async with httpx.AsyncClient(follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                
                total_size = int(response.headers.get("content-length", 0))
                
                with open(filepath, "wb") as f:
                    downloaded = 0
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        f.write(chunk)
                        downloaded += len(chunk)
                        
                        if total_size > 0:
                            progress = (downloaded / total_size) * 100
                            status = self.query_one("#status-bar", Static)
                            status.update(f"Downloading: {progress:.1f}%")


if __name__ == "__main__":
    import traceback
    
    # Configure logging with timestamps
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler('app.log', mode='a'),
            # logging.StreamHandler(sys.stdout)  # Uncomment to also log to console
        ]
    )
    logger = logging.getLogger(__name__)
    
    # Check for config file first
    config_path = Path("config.ini")
    if not config_path.exists():
        print("\n" + "="*60)
        print("ERROR: config.ini not found!")
        print("="*60)
        print("\nTo set up the application:")
        print("1. Copy the template file: cp config.ini.template config.ini")
        print("2. Edit config.ini and add your Mux API credentials:")
        print("   - token_id: Your Mux Token ID")
        print("   - token_secret: Your Mux Token Secret")
        print("\nYou can get these from: https://dashboard.mux.com/settings/access-tokens")
        print("="*60 + "\n")
        sys.exit(1)
    
    # Check if config has valid environment sections
    config = configparser.ConfigParser()
    config.read(config_path)
    
    # Count valid environment sections (not settings)
    valid_envs = 0
    for section in config.sections():
        if section == 'settings':
            continue
        
        if (config.has_option(section, 'token_id') and 
            config.has_option(section, 'token_secret')):
            
            token_id = config.get(section, 'token_id')
            token_secret = config.get(section, 'token_secret')
            
            # Skip if still has placeholder values
            if 'your_' not in token_id.lower() and 'your_' not in token_secret.lower():
                valid_envs += 1
    
    if valid_envs == 0:
        print("\nNo environments configured yet.")
        print("The app will guide you through adding your first environment...")
    
    print("Starting Mux Asset Manager...")
    print(f"Config loaded from: {config_path.absolute()}")
    print("Initializing TUI...")
    
    try:
        app = MuxManagerApp()
        app.run()
    except KeyboardInterrupt:
        print("\n\nApplication terminated by user (Ctrl+C)")
        sys.exit(0)
    except Exception as e:
        print("\n" + "="*60)
        print("FATAL ERROR: Application crashed!")
        print("="*60)
        print(f"\nError: {str(e)}")
        print("\nPossible causes:")
        print("- Invalid Mux API credentials")
        print("- Network connection issues")
        print("- Insufficient API permissions")
        print("- Missing Python dependencies (run: pip install -r requirements.txt)")
        print("\nFull error trace:")
        print("-"*40)
        traceback.print_exc()
        print("="*60 + "\n")
        sys.exit(1)