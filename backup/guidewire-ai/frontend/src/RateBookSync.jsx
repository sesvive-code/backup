import {useState} from 'react';

export const receiptMessages = {
  created: 'Synced to destination.',
  updated: 'Updated at destination.',
  unchanged: 'Already up to date at destination.',
};

export default function RateBookSync({bookId, request}) {
  const [pending, setPending] = useState(false);
  const [receipt, setReceipt] = useState(null);
  const [error, setError] = useState('');

  async function sync() {
    setPending(true);
    setReceipt(null);
    setError('');
    try {
      setReceipt(await request('/ratebook-sync/' + encodeURIComponent(bookId), {}));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(false);
    }
  }

  return <div className="actions">
    <button type="button" disabled={pending} onClick={sync}>
      {pending ? 'Syncing…' : 'Sync this Rate Book'}
    </button>
    <span role="status">{receipt && <>
      {receiptMessages[receipt.result]} <a href={receipt.destination}>Open destination</a>
    </>}</span>
    {error && <p role="alert">{error}</p>}
  </div>;
}
