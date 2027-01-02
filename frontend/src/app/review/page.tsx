import { permanentRedirect } from 'next/navigation';

export default function ReviewIndexPage() {
  permanentRedirect('/review/questions');
}
