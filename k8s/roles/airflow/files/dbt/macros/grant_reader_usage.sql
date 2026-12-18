{#- Grants the database's read-only role USAGE on each schema the run built. The role is
    `<database>_reader`, the name sports-db's init script creates. -#}
{% macro grant_reader_usage(schemas) %}
    {% for schema in schemas %}
        grant usage on schema {{ schema }} to {{ target.dbname }}_reader;
    {% endfor %}
{% endmacro %}
