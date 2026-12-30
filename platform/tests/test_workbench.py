import json
from pathlib import Path
import sqlite3

import pytest

from sqltoolkit.cli import checked, diff, emit, import_design, main, sqlite_ddl
from sqltoolkit.domain.schema.model import Database, Table, Column, PrimaryKey, ForeignKey


def schema():
    return Database(tables=[Table(name='people', columns=[Column(name='id', native_type='INTEGER', nullable=False)], primary_key=PrimaryKey(columns=['id']))])


@pytest.mark.parametrize('field,value', [('name',None),('name',123),('native_type',None),('native_type',123)])
def test_column_identity_is_never_coerced_from_nontext(field,value):
    args={'name':'id','native_type':'INTEGER',field:value}
    with pytest.raises(ValueError):Column(**args)


def save(tmp_path, db, name='schema.json'):
    p = tmp_path / name
    p.write_text(db.to_json(), encoding='utf-8')
    return p


def test_sqlite_executes_and_enforces_fk():
    db = schema()
    db.tables.append(Table(name='orders', columns=[Column(name='person', native_type='INTEGER')], foreign_keys=[ForeignKey(columns=['person'], ref_table='people', ref_columns=['id'])]))
    conn = sqlite3.connect(':memory:')
    conn.executescript(sqlite_ddl(checked(db)))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute('INSERT INTO orders VALUES (10)')
    conn.close()


def test_missing_local_fk_column():
    db = schema()
    db.tables[0].foreign_keys.append(ForeignKey(columns=['missing'], ref_table='people', ref_columns=['id']))
    with pytest.raises(ValueError, match='local column'):
        checked(db)


def test_nonunique_target():
    db = schema()
    db.tables[0].primary_key = None
    db.tables[0].foreign_keys.append(ForeignKey(columns=['id'], ref_table='people', ref_columns=['id']))
    with pytest.raises(ValueError, match='unique key'):
        checked(db)


def test_import_and_executable_ddl(tmp_path):
    p = tmp_path/'design.csv'
    p.write_text('table,column,type,nullable,primary_key\npeople,id,INTEGER,false,true\npeople,name,TEXT,true,false\n')
    db = import_design(p)
    assert len(db.tables[0].columns) == 2
    sqlite3.connect(':memory:').executescript(sqlite_ddl(db))


def test_xlsx_import_matches_csv(tmp_path):
    from openpyxl import Workbook
    p = tmp_path/'design.xlsx'
    book = Workbook()
    book.active.append(['table','column','type','nullable','primary_key'])
    book.active.append(['people','id','INTEGER',False,True])
    book.save(p)
    assert import_design(p).canonical() == schema().canonical()


def test_xlsx_formulas_rejected(tmp_path):
    from openpyxl import Workbook
    p = tmp_path/'design.xlsx'
    book = Workbook()
    book.active.append(['table','column','type'])
    book.active.append(['people','=1+1','INTEGER'])
    book.save(p)
    with pytest.raises(ValueError, match='Formulas'):
        import_design(p)


@pytest.mark.parametrize('row', ['people,id,INTEGER,maybe,false', 'people,id,INTEGER,true,true'])
def test_invalid_design(tmp_path, row):
    p=tmp_path/'bad.csv'
    p.write_text('table,column,type,nullable,primary_key\n'+row+'\n')
    with pytest.raises(ValueError):
        import_design(p)


def test_diff_check_and_no_change(tmp_path, capsys):
    before = save(tmp_path, schema())
    other = schema()
    other.tables[0].columns.append(Column(name='name', native_type='TEXT'))
    after = save(tmp_path, other, 'after.json')
    assert main(['diff',str(before),str(after),'--check']) == 3
    assert json.loads(capsys.readouterr().out)['changed']
    assert main(['diff',str(before),str(before),'--check']) == 0


def test_no_output_clobber(tmp_path):
    p=tmp_path/'result'
    p.write_text('original')
    with pytest.raises(FileExistsError):
        emit('new',str(p),[])
    assert p.read_text() == 'original'
    with pytest.raises(ValueError):
        emit('new',str(p),[p])


@pytest.mark.parametrize('kind', ['TEXT); DROP TABLE people;--','INTEGER DEFAULT 1','nonsense'])
def test_unknown_types_never_become_sql(kind):
    db=schema()
    db.tables[0].columns[0].native_type=kind
    with pytest.raises(ValueError):
        sqlite_ddl(db)


def test_missing_ref_structured_error(tmp_path, capsys):
    db=schema()
    db.tables[0].foreign_keys.append(ForeignKey(columns=['id'],ref_table='missing',ref_columns=['id']))
    p=save(tmp_path,db)
    assert main(['validate',str(p)]) == 2
    captured=capsys.readouterr()
    assert not captured.out
    assert 'unknown table' in json.loads(captured.err)['error']


def test_determinism_and_plan(tmp_path, capsys):
    p=save(tmp_path,schema())
    assert main(['normalize',str(p)]) == 0
    a=capsys.readouterr().out
    assert main(['normalize',str(p)]) == 0
    assert a == capsys.readouterr().out
    assert main(['plan',str(p)]) == 0
    assert json.loads(capsys.readouterr().out)['creation_order'] == ['public.people']


def test_receipt_replays_and_hashes_exact_report(tmp_path):
    import hashlib
    import json
    from sqltoolkit.cli import main

    source = tmp_path / "confidential-name.json"
    assert main(["import-design", str(Path(__file__).parents[1] / "examples" / "design.csv"),
                 "-o", str(source)]) == 0
    normal = tmp_path / "review.json"
    assert main(["plan", str(source), "-o", str(normal)]) == 0
    receipt = tmp_path / "receipt.json"
    assert main(["receipt", "plan", str(source), "-o", str(receipt)]) == 0
    data = json.loads(receipt.read_text())
    assert data["output"] == hashlib.sha256(normal.read_bytes()).hexdigest()
    assert data["inputs"] == [hashlib.sha256(source.read_bytes()).hexdigest()]
    assert source.name not in receipt.read_text()
    assert main(["verify-receipt", str(receipt), "plan", str(source)]) == 0
    source.write_bytes(source.read_bytes() + b"\n")
    assert main(["verify-receipt", str(receipt), "plan", str(source)]) == 3
    assert main(["receipt", "diff", str(source)]) == 2
