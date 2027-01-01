# List available recipes
default:
    @just --list

# Synchronise dependencies from the lockfile
install:
    uv sync --frozen

# Run one live collection
collect:
    uv run --frozen python -m gigaclear_watch.cli

# Run the twice-daily collector
watch:
    uv run --frozen python -m gigaclear_watch.cli --twice-daily

# Show counts from the latest local collection
summary:
    uv run --frozen python -m gigaclear_watch.cli --summary

# Rebuild the offline evidence analysis database
analyse:
    uv run --frozen python -m gigaclear_watch.analysis

# Show the latest offline analysis summary
analysis-summary:
    uv run --frozen python -m gigaclear_watch.analysis --summary

# Summarise document classifications
[positional-arguments]
classifications *args:
    uv run --frozen python -m gigaclear_watch.analysis --classifications "$@"

# List or filter classified documents
[positional-arguments]
documents *args:
    uv run --frozen python -m gigaclear_watch.analysis --documents "$@"

# Explain the classification of a URL or content evidence key
[positional-arguments]
explain-document +args:
    uv run --frozen python -m gigaclear_watch.analysis --explain "$@"

# Check reviewed document classifications against a local archive
[positional-arguments]
classification-regression +args:
    uv run --frozen python -m scripts.classification_regression "$@"

# Summarise eligibility coverage and review issues from a read-only archive
[positional-arguments]
eligibility *args:
    uv run --frozen python -m gigaclear_watch.analysis --eligibility "$@"

# Explain scoped eligibility for a URL or evidence key
[positional-arguments]
explain-eligibility +args:
    uv run --frozen python -m gigaclear_watch.analysis --explain-eligibility "$@"

# Export the complete eligibility inventory as JSON
[positional-arguments]
eligibility-json *args:
    uv run --frozen python -m gigaclear_watch.analysis --eligibility-json "$@"

# Run the test suite
test:
    uv run --frozen pytest -q

# Lint with Ruff
lint:
    uv run --frozen ruff check

# Apply Ruff formatting
format:
    uv run --frozen ruff format

# Check Ruff formatting
format-check:
    uv run --frozen ruff format --check

# Lint, check formatting and run tests
check: lint format-check test

# Build the Docker Compose image
build:
    docker compose build

# Start the Docker Compose service in the background
up:
    docker compose up -d

# Stop the Docker Compose service and keep the archive volume
down:
    docker compose down

# Follow the Docker Compose service logs
logs:
    docker compose logs -f collector
