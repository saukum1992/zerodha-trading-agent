terraform {
  required_version = ">= 1.12.0"

  # Native OCI Object Storage state backend with locking (`If-None-Match: *`).
  # Populate connection details in gitignored `backend.hcl` (see `backend.hcl.example`)
  # or run `python scripts/setup_oci_tfstate_backend.py` to create the private
  # versioned bucket and migrate local state automatically.
  backend "oci" {}

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = ">= 5.0.0"
    }
  }
}

provider "oci" {
  region = var.region
}
