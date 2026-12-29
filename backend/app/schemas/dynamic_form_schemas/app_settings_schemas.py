"""
App settings integration schemas.

This module defines field schemas for AppSettings integration types.
All schemas use the unified TypeSchema structure from base.py.
"""

from typing import List, Dict, Optional
from .base import (
    ConditionalField,
    FieldSchema,
    TypeSchema,
    convert_typed_schemas_to_dict,
)

CONVERSATION_ALERTS_TYPE = "ConversationAlerts"
DEFAULT_HOSTILITY_LIMIT = 50

# Define field schemas for each integration type
APP_SETTINGS_SCHEMAS: Dict[str, TypeSchema] = {
    "Zendesk": TypeSchema(
        name="Zendesk",
        fields=[
            FieldSchema(
                name="zendesk_subdomain",
                label="Zendesk Subdomain",
                type="text",
                required=True,
                placeholder="example.zendesk.com",
                description="Your Zendesk subdomain",
                encrypted=False,
            ),
            FieldSchema(
                name="zendesk_auth_method",
                label="Authentication Method",
                type="select",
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
                encrypted=False,
            ),
            FieldSchema(
                name="zendesk_email",
                label="Zendesk Email",
                type="text",
                required=True,
                placeholder="admin@example.com",
                description="Email address for API authentication",
                encrypted=False,
                conditional=ConditionalField(
                    field="zendesk_auth_method", value="api_token"
                ),
            ),
            FieldSchema(
                name="zendesk_api_token",
                label="Zendesk API Token",
                type="password",
                required=True,
                placeholder="Enter API token",
                description="Zendesk API token for authentication",
                encrypted=False,
                conditional=ConditionalField(
                    field="zendesk_auth_method", value="api_token"
                ),
            ),
            FieldSchema(
                name="zendesk_client_id",
                label="Zendesk Client ID",
                type="text",
                required=True,
                placeholder="Enter OAuth client ID",
                description="OAuth client (unique identifier) from Zendesk Admin Center",
                encrypted=False,
                conditional=ConditionalField(
                    field="zendesk_auth_method", value="oauth_client_credentials"
                ),
            ),
            FieldSchema(
                name="zendesk_client_secret",
                label="Zendesk Client Secret",
                type="password",
                required=True,
                placeholder="Enter OAuth client secret",
                description="OAuth client secret (client-credentials flow)",
                encrypted=True,
                conditional=ConditionalField(
                    field="zendesk_auth_method", value="oauth_client_credentials"
                ),
            ),
        ],
    ),
    "Salesforce": TypeSchema(
        name="Salesforce",
        fields=[
            FieldSchema(
                name="salesforce_instance_url",
                label="Instance URL",
                type="text",
                required=True,
                placeholder="https://myorg.my.salesforce.com",
                description="Your SalesForce instance (My Domain) URL",
                encrypted=False,
            ),
            FieldSchema(
                name="salesforce_client_id",
                label="Client ID (Consumer Key)",
                type="text",
                required=True,
                placeholder="Enter External Client App Consumer Key",
                description="OAuth2 consumer key of the External Client App (older orgs: Connected App)",
                encrypted=False,
            ),
            FieldSchema(
                name="salesforce_client_secret",
                label="Client Secret (Consumer Secret)",
                type="password",
                required=True,
                placeholder="Enter External Client App Consumer Secret",
                description="OAuth2 consumer secret of the External Client App (client-credentials flow)",
                encrypted=True,
            ),
        ],
    ),
    "WhatsApp": TypeSchema(
        name="WhatsApp",
        fields=[
            FieldSchema(
                name="whatsapp_token",
                label="WhatsApp Token",
                type="password",
                required=True,
                placeholder="Enter WhatsApp token",
                description="WhatsApp API token",
                encrypted=False,
            ),
            FieldSchema(
                name="phone_number_id",
                label="Phone Number ID",
                type="text",
                required=True,
                placeholder="Enter Phone Number ID",
                description="WhatsApp Phone Number ID",
                encrypted=False,
            ),
        ],
    ),
    "Gmail": TypeSchema(
        name="Gmail",
        fields=[
            FieldSchema(
                name="gmail_client_id",
                label="Gmail Client ID",
                type="text",
                required=True,
                placeholder="Enter Gmail Client ID",
                description="Google OAuth Client ID",
                encrypted=False,
            ),
            FieldSchema(
                name="gmail_client_secret",
                label="Gmail Client Secret",
                type="password",
                required=True,
                placeholder="Enter Gmail Client Secret",
                description="Google OAuth Client Secret",
                encrypted=False,
            ),
        ],
    ),
    "Microsoft": TypeSchema(
        name="Microsoft",
        fields=[
            FieldSchema(
                name="microsoft_client_id",
                label="Microsoft Client ID",
                type="text",
                required=True,
                placeholder="Enter Microsoft Client ID",
                description="Microsoft OAuth Client ID",
                encrypted=False,
            ),
            FieldSchema(
                name="microsoft_client_secret",
                label="Microsoft Client Secret",
                type="password",
                required=True,
                placeholder="Enter Microsoft Client Secret",
                description="Microsoft OAuth Client Secret",
                encrypted=False,
            ),
            FieldSchema(
                name="microsoft_tenant_id",
                label="Microsoft Tenant ID",
                type="text",
                required=True,
                placeholder="Enter Microsoft Tenant ID",
                description="Microsoft Azure Tenant ID",
                encrypted=False,
            ),
        ],
    ),
    "Slack": TypeSchema(
        name="Slack",
        fields=[
            FieldSchema(
                name="slack_bot_token",
                label="Slack Bot Token",
                type="password",
                required=True,
                placeholder="Enter Slack Bot Token",
                description="Slack Bot Token for authentication",
                encrypted=True,
            ),
            FieldSchema(
                name="slack_signing_secret",
                label="Slack Signing Secret",
                type="password",
                required=False,
                placeholder="Enter Slack Signing Secret",
                description="Slack Signing Secret for webhook verification",
                encrypted=True,
            ),
        ],
    ),
    "Jira": TypeSchema(
        name="Jira",
        fields=[
            FieldSchema(
                name="jira_subdomain",
                label="Jira Subdomain",
                type="text",
                required=True,
                placeholder="example.atlassian.net",
                description="Your Jira subdomain",
                encrypted=False,
            ),
            FieldSchema(
                name="jira_email",
                label="Jira Email",
                type="text",
                required=True,
                placeholder="admin@example.com",
                description="Email address for API authentication",
                encrypted=False,
            ),
            FieldSchema(
                name="jira_api_token",
                label="Jira API Token",
                type="password",
                required=True,
                placeholder="Enter API token",
                description="Jira API token for authentication",
                encrypted=False,
            ),
        ],
    ),
    "SMTP": TypeSchema(
        name="SMTP",
        fields=[
            FieldSchema(
                name="smtp_host",
                label="SMTP Host",
                type="text",
                required=True,
                placeholder="smtp.example.com",
                description="Hostname of the SMTP server",
                encrypted=False,
            ),
            FieldSchema(
                name="smtp_port",
                label="SMTP Port",
                type="number",
                required=True,
                placeholder="587",
                description="587 for STARTTLS, 465 for implicit TLS, 25 for plain",
                default=587,
                encrypted=False,
            ),
            FieldSchema(
                name="smtp_user",
                label="SMTP Username",
                type="text",
                required=False,
                placeholder="apikey or user@example.com",
                description="Username for SMTP authentication (leave empty for unauthenticated relays)",
                encrypted=False,
            ),
            FieldSchema(
                name="smtp_password",
                label="SMTP Password",
                type="password",
                required=False,
                placeholder="Enter SMTP password",
                description="Password / API key for SMTP authentication",
                encrypted=True,
            ),
            FieldSchema(
                name="smtp_from_email",
                label="From Email",
                type="text",
                required=True,
                placeholder="no-reply@example.com",
                description="Default sender address for outbound email",
                encrypted=False,
            ),
            FieldSchema(
                name="smtp_from_name",
                label="From Name",
                type="text",
                required=False,
                placeholder="GenAssist",
                description="Display name shown as the sender",
                encrypted=False,
            ),
            FieldSchema(
                name="smtp_use_tls",
                label="Use STARTTLS",
                type="boolean",
                required=False,
                description="Enable STARTTLS (recommended for port 587)",
                default=True,
                encrypted=False,
            ),
        ],
    ),
    # GEN-95: who hears when a scheduled ML pipeline run is kept, stopped or
    # failed. Slack posts with the bot token of the active Slack setting.
    "MLRunAlerts": TypeSchema(
        name="ML Run Alerts",
        fields=[
            FieldSchema(
                name="email_recipients",
                label="Email recipients",
                type="text",
                required=False,
                placeholder="owner@example.com, ml-team@example.com",
                description="Addresses emailed when a scheduled run is kept, stopped or failed, separated by commas. Needs SMTP set up.",
                encrypted=False,
            ),
            FieldSchema(
                name="slack_channel",
                label="Slack channel",
                type="text",
                required=False,
                placeholder="#ml-retrains or C0123456789",
                description="Channel (or a person's email for a direct message) posted to by the active Slack setting's bot. Invite the bot to the channel.",
                encrypted=False,
            ),
            FieldSchema(
                name="app_link",
                label="Web app address",
                type="text",
                required=False,
                placeholder="https://genassist.example.com",
                description="Where people open GenAssist, so an alert links to the model's page. Left empty, the alert names the model only.",
                encrypted=False,
            ),
        ],
    ),
    CONVERSATION_ALERTS_TYPE: TypeSchema(
        name="Conversation Alerts",
        fields=[
            FieldSchema(
                name="channel",
                label="Channel",
                type="text",
                required=True,
                encrypted=False,
            ),
            FieldSchema(
                name="agent_id",
                label="Agent",
                type="select",
                required=True,
                description="Only chats with this agent send alerts.",
                encrypted=False,
                options=[],
            ),
            FieldSchema(
                name="hostility_limit",
                label="Hostility limit",
                type="number",
                required=False,
                description="A chat alerts when its hostility score reaches this value, from 1 to 100.",
                default=DEFAULT_HOSTILITY_LIMIT,
                min=1,
                max=100,
                step=1,
                encrypted=False,
            ),
            FieldSchema(
                name="slack_channel",
                label="Slack channel",
                type="text",
                required=True,
                placeholder="#support-alerts or C0123456789",
                description="Channel (or a person's email for a direct message) posted to by the active Slack setting's bot. Invite the bot to the channel.",
                encrypted=False,
                conditional=ConditionalField(field="channel", value="slack"),
            ),
            FieldSchema(
                name="email_recipients",
                label="Email recipients",
                type="text",
                required=True,
                placeholder="lead@example.com, support@example.com",
                description="Addresses emailed for each alert, separated by commas. Needs SMTP set up and email sending switched on for this installation.",
                encrypted=False,
                conditional=ConditionalField(field="channel", value="email"),
            ),
            FieldSchema(
                name="app_link",
                label="Web app address",
                type="text",
                required=True,
                placeholder="https://genassist.example.com",
                description="Where people open GenAssist, so an alert links to the chat.",
                encrypted=False,
            ),
        ],
    ),
    "FileManagerSettings": TypeSchema(
        name="FileManagerSettings",
        fields=[
            FieldSchema(
                name="file_manager_enabled",
                label="File Manager Enabled",
                type="boolean",
                required=True,
                placeholder="Enable File Manager",
                description="Enable File Manager",
                encrypted=False,
            ),
            FieldSchema(
                name="file_manager_provider",
                label="Storage Provider",
                type="select",
                required=True,
                placeholder="Select Storage Provider",
                description="Storage Provider for the file manager",
                encrypted=False,
                options=[
                    { "label": "Local", "value": "local" },
                    { "label": "S3", "value": "s3" },
                    { "label": "Azure", "value": "azure" },
                    { "label": "GCS", "value": "gcs" },
                    { "label": "SharePoint", "value": "sharepoint" },
                ],
            ),
            FieldSchema(
                name="base_path",
                label="Base Path",
                type="text",
                required=False,
                placeholder="Enter Base Path",
                description="Base Path for the file manager",
                encrypted=False,
            ),
            FieldSchema(
                name="aws_bucket_name",
                label="AWS Bucket Name",
                type="text",
                required=False,
                placeholder="Enter AWS Bucket Name",
                description="AWS Bucket Name for the file manager",
                encrypted=False,
            ),
            FieldSchema(
                name="azure_container_name",
                label="Azure Container Name",
                type="text",
                required=False,
                placeholder="Enter Azure Container Name",
                description="Azure Container Name for the file manager",
                encrypted=False,
            ),
        ],
    ),
    "Security": TypeSchema(
        name="Security",
        fields=[
            FieldSchema(
                name="data_residency",
                label="Data Residency Zones",
                type="tags",
                required=False,
                description=(
                    "Restrict Bedrock LLM provider traffic to regions within these zones. "
                    "Leave empty for no restriction."
                ),
                encrypted=False,
                options=[
                    {"label": "European Union (EU)", "value": "EU"},
                    {"label": "Canada (CA)", "value": "CA"},
                    {"label": "United States (US)", "value": "US"},
                    {"label": "Asia Pacific (AP)", "value": "AP"},
                    {"label": "South America (SA)", "value": "SA"},
                    {"label": "Middle East (ME)", "value": "ME"},
                    {"label": "Africa (AF)", "value": "AF"},
                    {"label": "Israel (IL)", "value": "IL"},
                    {"label": "Mexico (MX)", "value": "MX"},
                ],
            ),
        ],
    ),
}

APP_SETTINGS_SCHEMAS_DICT = convert_typed_schemas_to_dict(APP_SETTINGS_SCHEMAS)


def get_schema_for_type(type_name: str) -> Optional[TypeSchema]:
    """Get the schema for a given type."""
    return APP_SETTINGS_SCHEMAS.get(type_name)


def get_all_schemas() -> Dict[str, TypeSchema]:
    """Get all schemas."""
    return APP_SETTINGS_SCHEMAS


def get_encrypted_fields_for_type(type_name: str) -> List[str]:
    """Get list of encrypted field names for a given type."""
    schema = get_schema_for_type(type_name)
    if not schema or not schema.fields:
        return []
    return [field.name for field in schema.fields if field.encrypted]
