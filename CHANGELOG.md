# Changelog

Changelog entries are added when the minor version changes (the second number). Patch builds on the dev branch are not listed individually.

## 1.1.0

### Added
- Immich Album output: add hits as they are found, remove discarded overlaps after cleanup
- Settings dialog (renamed from About): default output mode, default root path, Immich connection, clear local logs
- Overlap resolution: keep a clip if its unique portion has a hit; if neither unique portion has a hit, keep the longest
- Step tracker (Step 1 of 2: Analyzing, Step 2 of 2: Cleanup)
- Processed / Remaining counts, updated from the worker
- Second progress bar during the cleanup phase
- Motion sensitivity slider
- Per-camera zone storage for the session
- Editable polygons: drag corners, click an edge to add a point, drag a shape to move it
- Right-click menu: Delete point, Delete shape
- Undo / Redo
- Inclusion and exclusion zones with semi-transparent fills
- Confirmation before full-frame search and before clearing zones
- Per-day video counts and date range in the log
- Immich resume: skip clips already in the selected album
- Immich log CSV named from start date, end date, and mode
- Clear local log files in Settings
- Reference frame cache per camera
- Rotating file logs (last 10)
- Collapsible Drawing Zone and Extracted Faces / Cars sections
- Abort button while analysis is running
- Camera scan cancel button

### Changed
- Motion in Zone is the first and default detection mode
- Start Analysis becomes Abort while a job is running
- Status and spinner sit with the zone help; counts and step sit under that
- Scan message says it is scanning for videos from the selected cameras

### Fixed
- Full-frame search no longer happens silently when no zone is accepted
- Immich path and permission errors name the missing permission or the path mapping
- Window sizing when collapsing sections
- Edge point insertion and polygon dragging
