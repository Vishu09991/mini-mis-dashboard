"""Stage a complete set of UTF-8 reports before replacing visible output files."""
import csv
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from ..exceptions.detect import HEADER
from ..reconciliation.engine import export


def encode(value):
    """Emit Decimal directly as an exact JSON number, including trailing cents."""
    if isinstance(value, Decimal):
        return format(value, ".2f")
    if isinstance(value, dict):
        return "{" + ", ".join(json.dumps(k) + ": " + encode(v) for k,v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(encode(v) for v in value) + "]"
    return json.dumps(value,ensure_ascii=False,allow_nan=False)


def publish(folder, matches, evidence, exceptions, reports, *, write_bonus=None):
    folder.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        export(stage,matches,evidence)
        with (stage/"exceptions.csv").open("w",encoding="utf-8",newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(HEADER)
            writer.writerows(exceptions)
        (stage/"mis_summary.json").write_text(encode(reports)+"\n",encoding="utf-8")
        if write_bonus is not None:
            write_bonus(stage)
        files = sorted(stage.iterdir())
        saved = stage/"previous"
        saved.mkdir()
        replaced = []
        for file in files:
            if (folder/file.name).exists():
                shutil.copy2(folder/file.name,saved/file.name)
        try:
            for file in files:
                os.replace(file,folder/file.name)
                replaced.append(file.name)
        except OSError:
            for name in reversed(replaced):
                if (saved/name).exists():
                    os.replace(saved/name,folder/name)
                else:
                    (folder/name).unlink()
            raise
