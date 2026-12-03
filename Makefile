CORVUS_SHARE_DIR ?= /usr/share/corvus
PYTHON ?= python3
IMAGE_POLICY ?= update
RESCUE_TMPFS ?= false
BAKE_RAM ?= 32G
GENTOO_CACHE_DIR ?= /data/corvus-cache
USEPKG ?= true
GETBINPKG ?= true
GENTOO_KEYSERVER ?= hkps://keys.gentoo.org
OUTPUT_DIR ?= build/gentoo-rescue

.DEFAULT_GOAL := all
RECIPES_DIR := recipes
RESCUE_RECIPE_DIR := $(RECIPES_DIR)/gentoo-rescue
SCRIPTS_DIR := scripts
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
export CRV ?= crv

GENTOO_BUILDER := gentoo-glibc-systemd-builder
OUTPUTS := disk:gentoo-rescue template:gentoo-rescue-bake template:gentoo-rescue
IMAGE_CHECK := $(CORVUS_SHARE_DIR)/yaml/check-images.sh
GENTOO_BUILD_ARGS := --var cache_dir="$(GENTOO_CACHE_DIR)" --var USEPKG="$(USEPKG)" \
	--var GETBINPKG="$(GETBINPKG)" --var portage_keyserver="$(GENTOO_KEYSERVER)"
BUILD_ARGS := $(GENTOO_BUILD_ARGS) \
	--var rescue_tmpfs="$(RESCUE_TMPFS)" --var bake_ram="$(BAKE_RAM)"

define ensure-image
	+@status=0; bash "$(IMAGE_CHECK)" "disk:$(1):latest" || status=$$?; \
	case $$status in \
	  0) ;; \
	  3) $(MAKE) --no-print-directory build-image IMAGE="$(1)" IMAGE_POLICY=skip \
	    PYTHON="$(PYTHON)" GENTOO_CACHE_DIR="$(GENTOO_CACHE_DIR)" \
	    USEPKG="$(USEPKG)" GETBINPKG="$(GETBINPKG)" GENTOO_KEYSERVER="$(GENTOO_KEYSERVER)" ;; \
	  *) exit $$status ;; \
	esac
endef

.PHONY: all build ensure dependencies publish check clean rebuild cache-clean
.PHONY: bundle plan export upload test test-integration
all: build

build: dependencies
	+$(MAKE) --no-print-directory publish IMAGE_POLICY="$(IMAGE_POLICY)"

dependencies:
	$(call ensure-image,$(GENTOO_BUILDER))

publish: bundle
	"$(CRV)" build "$(RESCUE_RECIPE_DIR)/rescue.yml" --var image_if_exists="$(IMAGE_POLICY)" $(BUILD_ARGS) --wait

ensure:
	+@status=0; bash "$(IMAGE_CHECK)" $(OUTPUTS) || status=$$?; \
	case $$status in \
	  0) ;; \
	  3) $(MAKE) --no-print-directory build IMAGE_POLICY=skip ;; \
	  *) exit $$status ;; \
	esac

check:
	@bash "$(IMAGE_CHECK)" $(OUTPUTS)

rebuild:
	+$(MAKE) --no-print-directory build IMAGE_POLICY=overwrite

clean:
	rm -rf build

cache-clean:
	@:

bundle:
	"$(PYTHON)" -m imgkiln.bundle "$(RESCUE_RECIPE_DIR)/build.py" "$(RESCUE_RECIPE_DIR)/build.pyz" --include-module rescue_stages.py

plan: bundle
	RESCUE_TMPFS="$(RESCUE_TMPFS)" IMAGE_BUILD_PLAN=1 "$(PYTHON)" -I "$(RESCUE_RECIPE_DIR)/build.pyz"

export: export-helper
	"$(PYTHON)" "$(SCRIPTS_DIR)/export.py" "$(OUTPUT_DIR)"

upload: export-helper
	"$(PYTHON)" "$(SCRIPTS_DIR)/upload.py" "$(OUTPUT_DIR)"

test:
	CORVUS_SHARE_DIR="$(CORVUS_SHARE_DIR)" "$(PYTHON)" -m pytest -m 'not integration'

test-integration:
	"$(PYTHON)" -m pytest -m integration

.PHONY: usb-write usb-update
usb-write: export DEVICE := $(DEVICE)
usb-write:
	"$(PYTHON)" "$(SCRIPTS_DIR)/write_usb.py" "$$DEVICE"

usb-update: export DEVICE := $(DEVICE)
usb-update:
	"$(PYTHON)" "$(SCRIPTS_DIR)/update_usb.py" "$$DEVICE" --source "$(OUTPUT_DIR)"

GENTOO_IMAGES := $(foreach flavor,glibc-systemd musl-openrc,$(addprefix gentoo-$(flavor)-,builder headless headless-cloudinit))
RECIPE := $(patsubst %-headless-cloudinit,%-headless,$(patsubst gentoo-%,%,$(IMAGE)))
RECIPE_DIR := $(RECIPES_DIR)/$(RECIPE)
SEED := $(patsubst %-builder,gentoo-%-headless-cloudinit,$(RECIPE))
BUILDER := $(patsubst %-headless,gentoo-%-builder,$(RECIPE))
.PHONY: build-image upload-image validate-image export-helper
validate-image:
	@case " $(GENTOO_IMAGES) " in *" $(IMAGE) "*) ;; *) echo "Select IMAGE from $(GENTOO_IMAGES)" >&2; exit 2 ;; esac

build-image: validate-image
	$(if $(filter %-builder,$(RECIPE)),bash "$(IMAGE_CHECK)" "disk:$(SEED):latest",$(call ensure-image,$(BUILDER)))
	@for script in "$(RECIPE_DIR)"/build*.py; do \
	  "$(PYTHON)" -m imgkiln.bundle "$$script" "$${script%.py}.pyz"; \
	done
	"$(CRV)" build "$(RECIPE_DIR)/$(RECIPE).yml" --var image_if_exists="$(IMAGE_POLICY)" $(GENTOO_BUILD_ARGS) --wait

upload-image: validate-image
	"$(PYTHON)" "$(SCRIPTS_DIR)/upload.py" "$(OUTPUT_DIR)" --image "$(IMAGE)"

export-helper:
	$(call ensure-image,gentoo-glibc-systemd-headless)
	"$(CRV)" apply "$(RESCUE_RECIPE_DIR)/export-helper.yml" --wait
