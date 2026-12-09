PYTHON ?= python3
.DEFAULT_GOAL := all

.PHONY: all build rebuild build-image upload-image dependencies publish ensure check
.PHONY: bundle plan export upload upload-page clean test test-integration usb-write usb-update

# Build and upload all nine images.
all:
	"$(PYTHON)" scripts/build.py

# Build the rescue image and register its templates in Corvus.
build:
	"$(PYTHON)" scripts/build.py build gentoo-rescue

# Force a new version of the rescue image.
rebuild:
	"$(PYTHON)" scripts/build.py rebuild gentoo-rescue

# Build the image named by IMAGE.
build-image:
	"$(PYTHON)" scripts/build.py build "$$IMAGE"

# Upload the registered image named by IMAGE.
upload-image:
	"$(PYTHON)" scripts/build.py upload "$$IMAGE"

# Prepare the registered rescue builder.
dependencies:
	"$(PYTHON)" scripts/build.py dependencies

# Build rescue using its already prepared builder.
publish:
	"$(PYTHON)" scripts/build.py publish

# Fill missing rescue outputs.
ensure:
	"$(PYTHON)" scripts/build.py ensure

# Check that the rescue disk and templates are registered.
check:
	"$(PYTHON)" scripts/build.py check

# Bundle the rescue recipe and its local stages.
bundle:
	"$(PYTHON)" scripts/build.py bundle

# Print the selected image build stages.
plan:
	"$(PYTHON)" scripts/build.py plan

# Export the rescue boot payloads.
export:
	"$(PYTHON)" scripts/build.py export

# Publish the registered rescue image and offline update files.
upload:
	"$(PYTHON)" scripts/build.py upload

# Copy the download page and stylesheet to the server's document root.
upload-page:
	scp html/style.css html/index.html gentoo-rescue.v7k.me:/var/www/public/

# Remove the local build directory.
clean:
	"$(PYTHON)" scripts/build.py clean

# Run the local regression suite.
test:
	"$(PYTHON)" scripts/build.py test

# Run the Corvus boot integration tests.
test-integration:
	"$(PYTHON)" scripts/build.py test-integration

# Flash the rescue image to DEVICE.
usb-write:
	"$(PYTHON)" scripts/build.py usb-write "$$DEVICE"

# Update the existing rescue payloads on DEVICE.
usb-update:
	"$(PYTHON)" scripts/build.py usb-update "$$DEVICE"

.PHONY: format check-python
format:
	"$(PYTHON)" scripts/python_style.py

check-python:
	"$(PYTHON)" scripts/python_style.py --check
	"$(PYTHON)" -m mypy src tests/imgkiln scripts/python_style.py
