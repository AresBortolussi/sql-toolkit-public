import os
import subprocess
import uuid
import pytest
from sqltoolkit.domain.schema.model import Database,Table,Column,PrimaryKey,ForeignKey
from sqltoolkit.postgres import render

def fixture():
    return Database(tables=[Table(name='a',columns=[Column(name='id',native_type='INTEGER',nullable=False),Column(name='b_id',native_type='INTEGER')],primary_key=PrimaryKey(columns=['id']),foreign_keys=[ForeignKey(columns=['b_id'],ref_table='b',ref_columns=['id'])]),Table(name='b',columns=[Column(name='id',native_type='INTEGER',nullable=False),Column(name='a_id',native_type='INTEGER')],primary_key=PrimaryKey(columns=['id']),foreign_keys=[ForeignKey(columns=['a_id'],ref_table='a',ref_columns=['id'])])])

def test_cycles_deferred_until_tables_exist():
    sql=render(fixture());assert sql.index('CREATE TABLE public."b"')<sql.index('ALTER TABLE')

def test_unsupported_type_never_emitted():
    db=fixture();db.tables[0].columns[0].native_type='INTEGER; DROP TABLE t'
    with pytest.raises(ValueError):render(db)

@pytest.mark.skipif(not os.environ.get('SQLTK_POSTGRES_CONTAINER'),reason='requires disposable PostgreSQL container')
def test_real_postgres_fk_cycle_and_enforcement():
    container=os.environ['SQLTK_POSTGRES_CONTAINER']
    database='sqltk_test_'+uuid.uuid4().hex
    subprocess.run(['docker','exec',container,'createdb','-U','postgres',database],check=True,capture_output=True)
    try:
        def run(sql):
            return subprocess.run(['docker','exec','-i',container,'psql','-U','postgres','-d',database,'-v','ON_ERROR_STOP=1'],input=sql,text=True,capture_output=True)
        result=run(render(fixture()));assert result.returncode==0,result.stderr
        from sqltoolkit.catalog import PG_SQL, inventory
        import json
        reading = subprocess.run(
            ["docker", "exec", "-i", container, "psql", "-U", "postgres", "-d", database,
             "-qAt", "-v", "ON_ERROR_STOP=1", "-v", "schema=public", "-f", "-"],
            input=PG_SQL, text=True, capture_output=True, check=True,
        )
        catalog = inventory("postgres", "public", map(json.loads, reading.stdout.splitlines()))
        assert any(row["kind"] == "constraint" and "REFERENCES" in row["definition"]
                   for row in catalog["entries"])
        assert any(row["kind"] == "column" and row["name"] == "b_id" for row in catalog["entries"])
        assert run('INSERT INTO a VALUES (1,99);').returncode!=0
        result=run('INSERT INTO a VALUES(1,NULL); INSERT INTO b VALUES(2,1); UPDATE a SET b_id=2; SELECT * FROM a;')
        assert result.returncode==0,result.stderr
    finally:
        subprocess.run(['docker','exec',container,'dropdb','-U','postgres',database],check=True,capture_output=True)
