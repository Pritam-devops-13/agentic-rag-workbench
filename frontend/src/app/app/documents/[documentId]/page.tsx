import DocumentVersionsPage from "@/features/documents/document-versions-page";

export default async function DocumentVersionsRoute({ params }: { params: Promise<{ documentId: string }> }) {
  const { documentId } = await params;
  return <DocumentVersionsPage documentId={documentId} />;
}
