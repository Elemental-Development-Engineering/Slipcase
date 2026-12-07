/** Typed wrappers for the M7 AI-assisted intake routes (api-contract section 14), over the generated schema. */
import { api, ok, type Schemas } from "./client";

export type AiStatus = Schemas["AiStatusView"];
export type AiAnalysis = Schemas["AiAnalysisView"];
export type AiAnalysisCreate = Schemas["AiAnalysisCreate"];
export type AiAnalysisResponse = Schemas["AiAnalysisResponse"];
export type AiExtraction = Schemas["AiExtraction"];
export type AiCrossCheck = Schemas["AiCrossCheck"];
export type AiIdentifierCheck = Schemas["AiIdentifierCheck"];
export type AiErrorCode = NonNullable<AiAnalysis["error"]>["code"];
export type AiSetting = Schemas["AiSettingView"];

export type AiImageKind = NonNullable<AiAnalysis["source"]["image_kind"]>;
export type WorkTypeHint = NonNullable<AiAnalysisCreate["work_type"]>;

/** The non-file parts of a photo analysis (multipart, contract 14.1 I19). */
export interface AiPhotoFields {
  image_kind: AiImageKind;
  work_type?: WorkTypeHint | undefined;
}

type Idem = { "Idempotency-Key": string };

export const ai = {
  /** Always answers, AI on or off. */
  status: () => ok(api.GET("/api/v1/ai/status")) as Promise<AiStatus>,
  /** Queues one analysis (202). The caller must have shown the notice and got the person's explicit confirmation. */
  analyse: (body: AiAnalysisCreate, idem: Idem) => ok(api.POST("/api/v1/ai/analyses", { body, headers: idem })) as Promise<AiAnalysisResponse>,
  /**
   * Queues one analysis of a photo of a new item, sent with the request as multipart (202). The server
   * holds the photo only for the analysis unless a commit keeps it (`attach_analysis_image`).
   */
  analysePhoto: (file: File, fields: AiPhotoFields, idem: Idem) => {
    const form = new FormData();
    form.set("send_to_ai", "true");
    form.set("image_kind", fields.image_kind);
    if (fields.work_type) form.set("work_type", fields.work_type);
    form.set("file", file); // a File keeps its own name
    // openapi-fetch sends a FormData body as is (the browser sets the multipart boundary).
    return ok(api.POST("/api/v1/ai/analyses", { body: form as never, headers: idem })) as Promise<AiAnalysisResponse>;
  },
  get: (id: string) => ok(api.GET("/api/v1/ai/analyses/{id}", { params: { path: { id } } })) as Promise<AiAnalysis>,
};
