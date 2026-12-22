import { apiUrl, readResponse, jsonInit } from "../../api";
import type { RequestOf, ResponseOf, Schema } from "../../apiTypes";
export type ExtensionCatalog = ResponseOf<"/projects/agent-extensions", "get">;
const path = (root:string, suffix="")=>apiUrl(`/projects/agent-extensions${suffix}?project_root=${encodeURIComponent(root)}`);
export async function getExtensions(root:string):Promise<ExtensionCatalog> {
  return readResponse(await fetch(path(root)));
}
export async function reviewExtensions(root:string, manifest:Record<string,unknown>):Promise<ExtensionCatalog> {
  return readResponse(await fetch(path(root,"/review"),jsonInit("POST", {manifest})));
}
export async function admitExtensions(root:string, body:RequestOf<"/projects/agent-extensions","put">):Promise<ExtensionCatalog> {
  return readResponse(await fetch(path(root),jsonInit("PUT", body)));
}
export async function disableExtension(root:string,id:string,disabled:boolean,expected_sha256:string):Promise<ExtensionCatalog> {
  return readResponse(await fetch(path(root,"/disable"),jsonInit("POST", {id,disabled,expected_sha256})));
}
