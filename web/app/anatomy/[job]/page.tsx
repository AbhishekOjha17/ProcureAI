import Shell from "@/components/Shell";
import Anatomy from "@/components/Anatomy";
export default async function Page({ params }: { params: Promise<{ job: string }> }) {
  const { job } = await params;
  return <Shell active="/anatomy" dark><Anatomy jobId={job} /></Shell>;
}
