# openhop automated setup

Automated installer for openhop on Windows, Linux, and macOS.

## Quick Start

### Installation

**Windows:**
```powershell
powershell -ExecutionPolicy Bypass -File installers\install.ps1
```

**Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/installers/install.sh | bash
```

**macOS:**
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/installers/install.sh | bash
```

### Dashboard

After installation, run the interactive dashboard from anywhere:

```bash
opencode-dashboard
```

## Documentation

Full documentation is available in the `docs/` folder:

- **[docs/README.md](docs/README.md)** — User guide, installation, usage
- **[docs/DOCUMENTATION.md](docs/DOCUMENTATION.md)** — Technical documentation, architecture, troubleshooting

## Project Structure

```
openhop-setup/
├── installers/         # Installation scripts
├── dashboard/          # Interactive CLI dashboard
├── docs/               # Documentation
└── README.md           # This file
```

## License

MIT — see [docs/LICENSE](docs/LICENSE)

## About

This is a wrapper script around the official openhop project from [openhop.cfd](https://openhop.cfd).
