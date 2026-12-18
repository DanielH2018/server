{#- A model's `+schema` is its schema's whole name, so the marts land in `nfl_mart`, not dbt's
    default `nfl_nfl_mart`. -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
