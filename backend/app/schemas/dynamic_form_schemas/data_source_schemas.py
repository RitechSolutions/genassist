"""
Data source connection schemas.

This module defines field schemas for data source connection types.
All schemas use the unified TypeSchema structure from base.py.
"""

from typing import Dict, List

from app.core.config.settings import settings

from .base import (
    ConditionalField,
    FieldSchema,
    TypeSchema,
    convert_typed_schemas_to_dict,
)


def s3_key_fields(use_server_role: bool) -> List[FieldSchema]:
    """The S3 key fields, on the General tab: required, or optional when the server's own AWS access may be used."""
    fields = []
    for name, label in (("access_key", "Access key"), ("secret_key", "Secret key")):
        if use_server_role:
            description = "Leave empty to use the server's own AWS access (its role, or AWS keys set on the server)"
        else:
            description = f"Enter {label.lower()}"
        fields.append(
            FieldSchema(
                name=name,
                type="password",
                label=label,
                required=not use_server_role,
                description=description,
                advanced=False,
            )
        )
    return fields


# Define field schemas for each data source type
DATA_SOURCE_SCHEMAS: Dict[str, TypeSchema] = {
    "S3": TypeSchema(
        name="S3",
        fields=[
            *s3_key_fields(settings.S3_DATA_SOURCES_USE_SERVER_ROLE),
            FieldSchema(
                name="region",
                type="text",
                label="Region",
                required=True,
                description="Enter region",
            ),
            FieldSchema(
                name="bucket_name",
                type="text",
                label="Bucket name",
                required=True,
                description="Enter bucket name",
            ),
            FieldSchema(
                name="prefix",
                type="text",
                label="Prefix",
                required=True,
                description="Enter prefix",
            ),
        ],
    ),
    "Database": TypeSchema(
        name="Database",
        fields=[
            FieldSchema(
                name="database_type",
                type="select",
                label="Database type",
                required=True,
                options=[
                    {"value": "postgresql", "label": "PostgreSQL"},
                    {"value": "mysql", "label": "MySQL"},
                    {"value": "mssql", "label": "MSSQL"},
                ],
            ),
            FieldSchema(
                name="database_host",
                type="text",
                label="Database host",
                required=True,
                description="Enter database host",
            ),
            FieldSchema(
                name="database_port",
                type="number",
                label="Database port",
                required=True,
                description="Enter database port",
            ),
            FieldSchema(
                name="database_name",
                type="text",
                label="Database name",
                required=True,
                description="Enter database name",
            ),
            FieldSchema(
                name="database_user",
                type="text",
                label="Database user",
                required=True,
                description="Enter database user",
            ),
            FieldSchema(
                name="database_password",
                type="password",
                label="Database password",
                required=True,
                description="Enter database password",
            ),
            FieldSchema(
                name="allowed_tables",
                type="tags",
                label="Allowed tables",
                required=False,
                description="Enter allowed tables",
                placeholder="table1, table2",
            ),
            FieldSchema(
                name="ssh_tunnel_host",
                type="text",
                label="SSH tunnel host",
                required=False,
                description="Enter SSH tunnel host",
            ),
            FieldSchema(
                name="ssh_tunnel_port",
                type="number",
                label="SSH tunnel port",
                required=False,
                description="Enter SSH tunnel port",
            ),
            FieldSchema(
                name="ssh_tunnel_user",
                type="text",
                label="SSH tunnel user",
                required=False,
                description="Enter SSH tunnel user",
            ),
            FieldSchema(
                name="ssh_tunnel_private_key",
                type="password",
                label="SSH tunnel private key",
                required=False,
                description="Enter SSH tunnel private key",
            ),
        ],
    ),
    "URL": TypeSchema(
        name="URL",
        fields=[
            FieldSchema(
                name="url",
                type="text",
                label="Web page URL",
                required=True,
                description="https://example.com/your-doc",
            )
        ],
    ),
    "Snowflake": TypeSchema(
        name="Snowflake",
        fields=[
            FieldSchema(
                name="account",
                type="text",
                label="Account",
                required=True,
                description="Enter Snowflake account identifier",
            ),
            FieldSchema(
                name="database",
                type="text",
                label="Database",
                required=True,
                description="Enter Snowflake database name",
            ),
            FieldSchema(
                name="username",
                type="text",
                label="User",
                required=True,
                description="Enter Snowflake username",
            ),
            FieldSchema(
                name="warehouse",
                type="text",
                label="Warehouse",
                required=True,
                description="Enter Snowflake warehouse name",
            ),
            FieldSchema(
                name="auth_method",
                type="select",
                label="Authentication Method",
                required=True,
                options=[
                    {"value": "password", "label": "Password"},
                    {"value": "private_key", "label": "Private Key (Recommended)"},
                ],
                description="Choose authentication method for Snowflake connection",
            ),
            FieldSchema(
                name="password",
                type="password",
                label="Password",
                required=True,
                description="Enter Snowflake password",
                conditional=ConditionalField(field="auth_method", value="password"),
            ),
            FieldSchema(
                name="private_key_file",
                type="files",
                label="Private Key File",
                required=True,
                description="Upload RSA private key file for authentication",
                conditional=ConditionalField(field="auth_method", value="private_key"),
            ),
            FieldSchema(
                name="private_key_passphrase",
                type="password",
                label="Private Key Passphrase",
                required=False,
                description="Enter passphrase for encrypted private key (if applicable)",
                conditional=ConditionalField(field="auth_method", value="private_key"),
            ),
            FieldSchema(
                name="schema",
                type="text",
                label="Schema",
                required=False,
                description="Enter Snowflake schema name",
                placeholder="PUBLIC",
                advanced=True,
            ),
            FieldSchema(
                name="role",
                type="text",
                label="Role",
                required=False,
                description="Enter Snowflake role",
                advanced=True,
            ),
            FieldSchema(
                name="allowed_tables",
                type="tags",
                label="Allowed tables",
                required=False,
                description="Tables this connection may read",
                placeholder="ORDERS, CUSTOMERS",
                advanced=True,
            ),
        ],
    ),
    "Zendesk": TypeSchema(
        name="Zendesk",
        fields=[
            FieldSchema(
                name="subdomain",
                type="text",
                label="Zendesk Subdomain",
                required=True,
                description="Use Zendesk subdomain (e.g., yourcompany.zendesk.com)",
                placeholder="yourcompany.zendesk.com",
            ),
            FieldSchema(
                name="auth_method",
                type="select",
                label="Authentication Method",
                required=True,
                default="oauth_client_credentials",
                options=[
                    {
                        "value": "oauth_client_credentials",
                        "label": "OAuth Client Credentials (Recommended)",
                    },
                    {"value": "api_token", "label": "API Token (Legacy)"},
                ],
                description=(
                    "Zendesk is removing API tokens on 2027-04-30. Use OAuth client "
                    "credentials for new connections."
                ),
            ),
            FieldSchema(
                name="email",
                type="text",
                label="Email",
                required=True,
                description="Zendesk account email address",
                placeholder="user@example.com",
                conditional=ConditionalField(field="auth_method", value="api_token"),
            ),
            FieldSchema(
                name="api_token",
                type="password",
                label="API Token",
                required=True,
                description="Zendesk API token for authentication",
                conditional=ConditionalField(field="auth_method", value="api_token"),
            ),
            FieldSchema(
                name="client_id",
                type="text",
                label="Client ID",
                required=True,
                description="OAuth client (unique identifier) from Zendesk Admin Center",
                conditional=ConditionalField(
                    field="auth_method", value="oauth_client_credentials"
                ),
            ),
            FieldSchema(
                name="client_secret",
                type="password",
                label="Client Secret",
                required=True,
                description="OAuth client secret (client-credentials flow)",
                conditional=ConditionalField(
                    field="auth_method", value="oauth_client_credentials"
                ),
            ),
            FieldSchema(
                name="locale",
                type="text",
                label="Locale",
                required=False,
                description="Locale for articles (e.g., 'en-us'). Leave empty to sync all locales.",
                placeholder="en-us",
                advanced=True,
            ),
            FieldSchema(
                name="category_id",
                type="tags",
                label="Category IDs",
                required=False,
                description="Optional: Only sync articles from these categories (comma-separated numeric IDs). Leave empty to sync all categories.",
                placeholder="e.g. 3600001, 3600002",
                advanced=True,
            ),
            FieldSchema(
                name="section_id",
                type="number",
                label="Section ID",
                required=False,
                description="Optional: Only sync articles from a specific section. Leave empty to sync all sections.",
                advanced=True,
            ),
        ],
    ),
    "salesforce": TypeSchema(
        name="SalesForce",
        fields=[
            FieldSchema(
                name="content_field",
                type="text",
                label="Article Content Field",
                required=True,
                description=(
                    "API name of the SalesForce Knowledge rich-text article-body field "
                    "to ingest (e.g., 'Article_Body__c')."
                ),
                placeholder="ArticleBody__c",
            ),
            FieldSchema(
                name="language",
                type="text",
                label="Language",
                required=False,
                description="Optional: only sync articles in this language (e.g., 'en_US'). Leave empty to sync all.",
                placeholder="en_US",
                advanced=True,
            ),
            FieldSchema(
                name="data_category",
                type="text",
                label="Data Category",
                required=False,
                description=(
                    "Optional: only sync articles in this data category, using SalesForce "
                    "'WITH DATA CATEGORY' syntax (e.g., 'Geography__c ABOVE usa__c')."
                ),
                placeholder="Geography__c ABOVE usa__c",
                advanced=True,
            ),
        ],
    ),
    "gmail": TypeSchema(
        name="Gmail",
        fields=[],
    ),
    "google_drive": TypeSchema(
        name="Google Drive",
        fields=[],
    ),
    "o365": TypeSchema(
        name="Office 365",
        fields=[],
    ),
    "smb_share_folder": TypeSchema(
        name="Network Share/Folder",
        fields=[
            FieldSchema(
                name="use_local_fs",
                type="boolean",
                label="Use Local Filesystem",
                required=True,
                default=False,
                description="Toggle to use a local filesystem path instead of an SMB network share",
            ),
            FieldSchema(
                name="local_root",
                type="text",
                label="Local Root Path",
                required=True,
                description="Absolute path to the local folder",
                placeholder="/mnt/data",
                conditional=ConditionalField(field="use_local_fs", value=True),
            ),
            FieldSchema(
                name="smb_host",
                type="text",
                label="SMB Host",
                required=True,
                description="Hostname or IP address of the SMB server",
                conditional=ConditionalField(field="use_local_fs", value=False),
            ),
            FieldSchema(
                name="smb_port",
                type="number",
                label="SMB Port",
                required=False,
                placeholder="445",
                conditional=ConditionalField(field="use_local_fs", value=False),
            ),
            FieldSchema(
                name="smb_share",
                type="text",
                label="SMB Share Name",
                required=True,
                description="Name of the SMB share",
                conditional=ConditionalField(field="use_local_fs", value=False),
            ),
            FieldSchema(
                name="smb_user",
                type="text",
                label="SMB Username",
                required=False,
                description="Username for SMB authentication",
                conditional=ConditionalField(field="use_local_fs", value=False),
            ),
            FieldSchema(
                name="smb_password",
                type="password",
                label="SMB Password",
                required=False,
                description="Password for SMB authentication",
                conditional=ConditionalField(field="use_local_fs", value=False),
            ),
        ],
    ),
    "azure_blob": TypeSchema(
        name="Azure Blob Storage",
        fields=[
            FieldSchema(
                name="connection_string",
                type="password",
                label="Connection String",
                required=True,
                description="Azure Blob Storage connection string",
            ),
            FieldSchema(
                name="container",
                type="text",
                label="Container Name",
                required=True,
                description="Name of the Azure Blob container",
            ),
        ],
    ),
}
DATA_SOURCE_SCHEMAS_DICT = convert_typed_schemas_to_dict(DATA_SOURCE_SCHEMAS)
