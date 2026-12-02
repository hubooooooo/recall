import { useParams } from "react-router";
import { TopicContent } from "@/components/TopicContent";
import { Page } from "@/components/PageHeader";

export function TopicPage() {
  const { topicId = "" } = useParams();
  return <Page><TopicContent key={topicId} id={Number(topicId)} /></Page>;
}
