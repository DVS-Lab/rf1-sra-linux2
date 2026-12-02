# Run Record: sharedreward-wave1-ratings-5b897768

- Timestamp: 20261125-143751
- Branch: main
- Commit: 0c4cafba
- Host: CLA19787.tu.temple.edu
- User: tug87422
- Working directory: `/ZPOOL/data/projects/rf1-sra-linux2`
- Raw log: `/ZPOOL/data/projects/rf1-sra-linux2/logs/runs/20261125-143751_sharedreward-wave1-ratings-5b897768.log`
- Command exit: 0
- Check exit: 0
- Summary: CHECK PASSED: 334 files verified.

## Command

```bash
python3 /ZPOOL/data/projects/rf1-sra-linux2/work/sharedreward-ratings.mFo7tb/code/sharedreward_ratings.py --project-root /ZPOOL/data/projects/rf1-sra-linux2 --apply
```

## Check

```bash
python3 /ZPOOL/data/projects/rf1-sra-linux2/work/sharedreward-ratings.mFo7tb/code/sharedreward_ratings.py --project-root /ZPOOL/data/projects/rf1-sra-linux2 --check
```

## Full Log

```text
RUN START: 20261125-143751
PROJECT_ROOT: /ZPOOL/data/projects/rf1-sra-linux2
GIT: main 0c4cafba
HOST: CLA19787.tu.temple.edu
USER: tug87422
PWD: /ZPOOL/data/projects/rf1-sra-linux2
COMMAND: python3 /ZPOOL/data/projects/rf1-sra-linux2/work/sharedreward-ratings.mFo7tb/code/sharedreward_ratings.py --project-root /ZPOOL/data/projects/rf1-sra-linux2 --apply

{"ratings_qc_pass": 286, "responses": 1980, "roster": 352, "statuses": {"complete": 330, "missing_source": 22}, "superseded_blocks": 5, "unlinked_source_ids": 3}
CHECK PASSED: 334 files verified.

COMMAND EXIT: 0

CHECK COMMAND: python3 /ZPOOL/data/projects/rf1-sra-linux2/work/sharedreward-ratings.mFo7tb/code/sharedreward_ratings.py --project-root /ZPOOL/data/projects/rf1-sra-linux2 --check

{"ratings_qc_pass": 286, "responses": 1980, "roster": 352, "statuses": {"complete": 330, "missing_source": 22}, "superseded_blocks": 5, "unlinked_source_ids": 3}
CHECK PASSED: 334 files verified.

CHECK EXIT: 0
```
