"""Bounded PostgreSQL DDL. FK cycles use an explicit second constraint phase."""
from .capabilities import scalar_type_supported
from .domain.schema.model import Database
from .ddl_templates import TableDDL, render_script


def render(db: Database) -> str:
    from .cli import checked, quote
    checked(db)
    if db.dialect.value not in {'generic','postgres'}:
        raise ValueError('PostgreSQL renderer accepts generic/postgres IR only')
    if db.views or db.sequences:
        raise ValueError('PostgreSQL views/sequences are not supported yet')
    result = []
    deferred=[]
    for table in sorted(db.tables,key=lambda t:t.qualified_name):
        if table.schema_name!='public' or table.indexes or table.check_constraints:
            raise ValueError('Only public schema, without checks/indexes, is supported')
        lines=[]
        for col in table.columns:
            kind=col.native_type.upper()
            if not scalar_type_supported("postgres", kind):
                raise ValueError(f'Unsupported PostgreSQL type: {col.native_type}')
            if col.default is not None or col.is_identity:
                raise ValueError('Defaults/identity are not supported yet')
            lines.append(quote(col.name)+' '+kind+(' NOT NULL' if not col.nullable else ''))
        if table.primary_key:
            lines.append('PRIMARY KEY ('+', '.join(map(quote,table.primary_key.columns))+')')
        for constraint in table.unique_constraints:
            lines.append('UNIQUE ('+', '.join(map(quote,constraint.columns))+')')
        for fk in table.foreign_keys:
            if fk.deferrable or fk.ref_schema not in {None,'public'}:
                raise ValueError('Deferred/cross-schema FK unsupported')
            action=lambda a:a.value.upper().replace('_',' ')
            deferred.append('ALTER TABLE public.'+quote(table.name)+' ADD FOREIGN KEY ('+', '.join(map(quote,fk.columns))+') REFERENCES public.'+quote(fk.ref_table)+' ('+', '.join(map(quote,fk.ref_columns))+') ON DELETE '+action(fk.on_delete)+' ON UPDATE '+action(fk.on_update)+';')
        result.append(TableDDL("public." + quote(table.name), lines))
    return render_script("postgres", result, deferred)
