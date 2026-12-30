# Releasing `isabelle-semantic-embedding` and the two data packages

This adds to the SKILL conda-release (xqyww123/isabelle-packaging-ci, `.claude/skills/conda-release/SKILL.md`).

`isabelle-semantic-embedding`, the library, has no steps of its own. The data packages, `isabelle-semantic-data` and
`isabelle-semantic-data-vec-afp`, are always released together, by the steps below.

## The data packages

They ship the snapshot of the semantic database that the owner put on Hugging Face, so what was synced is what ships,
never a local database. That snapshot is uploaded beforehand, by the SKILL sync-semantic-embedding-db (in MLML) and
only on the owner's order: that upload is never a release step. The upload of the built `.conda` files in step 6 below
is one.

The export ships the theories of the newest Isabelle release, and goes by the theory hashes that the database saw last.
So directly before a snapshot is packaged, `isabelle-semantics collect --migrate-on-hash-change --dry-run` over all
theories of the release must report nothing to interpret.

The packages are built on a big-memory machine, not on the runner: rattler-build needs about twice the finished
`.conda` in RAM (16 GB measured), and the larger one is about 9 GB. `release-semantic-db.yml` takes the two finished
files, checks, publishes and smoke-tests them.

On a machine with ≥ 40 GB RAM, ≥ 100 GB disk and a fast link (cslh19 did it: download 4 min, unpacking and export
20 min, rattler-build 12 min, upload 20 min), work in a new, empty directory outside every repository checkout.
The snapshot extracts to a directory named `Isabelle_Semantic_Embedding`, the name of the live database in `~/.cache`
and of this repository's Python package directory (which, in the working directory, would also shadow the library of
step 1), and step 4 deletes it.

1. An environment with the **channel's own library**, so the export is the one that users' libraries read:

   ```sh
   micromamba create -y -p ./env --override-channels -c https://conda-ci.qiyuan.me -c conda-forge python=3.12 "isabelle-semantic-embedding>=0.9.0" huggingface_hub zstd
   ```
2. The data recipe depends on one version of `isabelle-afp`, which must be the AFP that the records were collected
   from. Take its version from `conda/isabelle-semantic-data/recipe.yaml`, install the package, and compare it with the
   AFP on the machine that ran the collection (`<AFP>` is that directory there; copy `afp.sha256` to it):

   ```sh
   micromamba create -y -p ./afpenv --no-deps --override-channels -c https://conda-ci.qiyuan.me -c conda-forge "isabelle-afp==<version>"
   (cd ./afpenv/share/isabelle-afp && find etc thys tools -type f -print0 | sort -z | xargs -0 sha256sum) > afp.sha256
   (cd <AFP> && sha256sum --quiet -c) < afp.sha256
   ```

   The last command must print nothing and exit 0. Otherwise stop and tell the owner. A warning about the package's link
   script is expected: there is no Isabelle in that environment.
3. Download the snapshot, with the cached HF token:
   `hf_hub_download(repo_id="ANTPG/MLML-data", repo_type="dataset", filename="contrib/Semantic_Embedding/Isabelle_Semantic_Embedding.tar.zst")`.
   The path it returns is a **symlink**: `readlink -f` it, since `zstd` refuses symlinked inputs and `stat` without
   `-L` reports the link's size. Check its size against the `size` of its entry in MLML's `data/manifest.json` as
   pushed (`git -C ~/Current/MLML fetch origin`, then `git -C ~/Current/MLML show origin/main:data/manifest.json`); if
   they differ, stop and ask the owner.
4. `zstd -dc … | tar -x` in that directory, then export and delete the extracted database:

   ```sh
   SEMANTIC_DB_DIR=<the tarball's single top directory> ./env/bin/isabelle-semantics export export
   ```

   It writes one payload per package, `export/isabelle-semantic-data` and `export/isabelle-semantic-data-vec-afp`. If it
   refuses, its message says what is wrong with the snapshot: stop and tell the owner. If it prints `left out <n> theorems
   declared outside the distribution and the AFP: …`, tell the owner all the names and go on: the line cannot tell which
   of these theorems the distribution or the AFP states as well, and such a one is then missing from the package. If it
   prints `<n> interpretations were declared in …` (or `1 interpretation was declared in theory …`), tell the owner every
   theory it names and go on: the package ships the texts that these theories declared.
5. Build both packages with rattler-build 0.69.1, with `--recipe` the path of
   `conda/isabelle-semantic-data/recipe.yaml` in a checkout of this repository at the head of its default branch,
   `SEMANTIC_DATA_EXPORT` set to the absolute path of step 4's `export` directory and `SEMANTIC_DATA_VERSION` set to the
   version of the payloads' own `MANIFEST.json` (not MLML's `data/manifest.json`):

   ```sh
   ./env/bin/python -c "import json; from Isabelle_Semantic_Embedding.snapshot_sync import version_of_created_at as v; print(v(json.load(open('export/isabelle-semantic-data/MANIFEST.json'))['created_at']))"
   ```

   Pass `--build-num <N>`, the build number the SKILL gives ("8. The build number"; 0 on a first run, since every
   export is a new version), `--no-test`, `--output-dir` a new directory, and
   `-c https://conda-ci.qiyuan.me -c conda-forge`, and put **`TMPDIR` on a real disk**: rattler-build stages the archive
   under `/tmp`, which on cslh19 is a 32 GB tmpfs.
6. Upload both `.conda` files to the dataset `ANTPG/MLML-data` under `contrib/Semantic_Embedding/conda/`
   (`HfApi().upload_file(..., repo_id="ANTPG/MLML-data", repo_type="dataset")`, commit message naming the machine).
   They are release artifacts, not dev-sync files: they are **not** added to `data/manifest.json`.
7. One dispatch (the SKILL, "6. A dispatch"), with `build_number` the number step 5 built with:

   ```sh
   gh workflow run release-semantic-db.yml -R xqyww123/Isabelle_Semantic_Embedding -f prebuilt=contrib/Semantic_Embedding/conda/<isabelle-semantic-data file> -f prebuilt_vec_afp=contrib/Semantic_Embedding/conda/<isabelle-semantic-data-vec-afp file> -f build_number=<N> -f dry_run=false
   ```

   The sanity step fails when a package's version disagrees with its `MANIFEST.json`, its build number with
   `build_number`, or when the two files come from two exports. An uploaded `.conda` keeps what it was built with: the
   build number, the recipe, and the payload exported by step 1's library. So when a new run (the SKILL, "9. When a job
   fails") needs another build number ("8. The build number") or a fix in the recipe or in
   `isabelle-semantic-embedding`, build both again: start at step 4 (step 5 moved the payloads into the packages; the
   new export is a new version), or at step 1 for a fix in `isabelle-semantic-embedding`; build with the SKILL's number,
   and upload the new files in step 6. Any other new run dispatches the same files.
