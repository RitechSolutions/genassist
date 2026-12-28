import { apiRequest } from "@/config/api";
import {
  CreateTemplateFromAgentPayload,
  InstallTemplateResponse,
  Template,
  TemplateListItem,
} from "@/interfaces/template.interface";

const BASE = "genagent/templates";

export const getTemplates = async (): Promise<TemplateListItem[]> => {
  // A 403 carries the reason (marketplace off, missing permission), so it reaches the caller.
  const data = await apiRequest<TemplateListItem[]>(
    "GET",
    BASE,
    undefined,
    {},
    { rethrowForbidden: true }
  );
  return Array.isArray(data) ? data : [];
};

export const getTemplate = async (id: string): Promise<Template | null> => {
  return apiRequest<Template>("GET", `${BASE}/${id}`);
};

export const installTemplate = async (
  id: string,
  name?: string
): Promise<InstallTemplateResponse> => {
  const res = await apiRequest<InstallTemplateResponse>(
    "POST",
    `${BASE}/${id}/install`,
    { name: name ?? null },
    {},
    { rethrowForbidden: true }
  );
  if (!res) throw new Error("Failed to install template");
  return res;
};

export const createTemplateFromAgent = async (
  payload: CreateTemplateFromAgentPayload
): Promise<Template> => {
  const res = await apiRequest<Template>(
    "POST",
    `${BASE}/from-agent`,
    payload as unknown as Record<string, unknown>,
    {},
    { rethrowForbidden: true }
  );
  if (!res) throw new Error("Failed to save template");
  return res;
};

export const deleteTemplate = async (id: string): Promise<void> => {
  await apiRequest(
    "DELETE",
    `${BASE}/${id}`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
};

export const publishTemplate = async (id: string): Promise<Template> => {
  const res = await apiRequest<Template>(
    "POST",
    `${BASE}/${id}/publish`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
  if (!res) throw new Error("Failed to publish template");
  return res;
};

export const getReviewQueue = async (): Promise<TemplateListItem[]> => {
  const data = await apiRequest<TemplateListItem[]>(
    "GET",
    `${BASE}/review`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
  return Array.isArray(data) ? data : [];
};

// A submission waiting for review, with its design.
export const getReviewTemplate = async (id: string): Promise<Template | null> => {
  return apiRequest<Template>("GET", `${BASE}/review/${id}`);
};

export const approveTemplate = async (id: string): Promise<void> => {
  await apiRequest(
    "POST",
    `${BASE}/review/${id}/approve`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
};

export const rejectTemplate = async (
  id: string,
  reason?: string
): Promise<void> => {
  await apiRequest(
    "POST",
    `${BASE}/review/${id}/reject`,
    { reason: reason ?? null },
    {},
    { rethrowForbidden: true }
  );
};

/** Withdraw the caller's published copy of their own template (by private id). */
export const unpublishTemplate = async (id: string): Promise<void> => {
  await apiRequest(
    "POST",
    `${BASE}/${id}/unpublish`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
};

/** Master-admin removal of a published/community template (by master id). */
export const removeGlobalTemplate = async (id: string): Promise<void> => {
  await apiRequest(
    "DELETE",
    `${BASE}/review/${id}`,
    undefined,
    {},
    { rethrowForbidden: true }
  );
};
