import './App.css'
// src/App.tsx
import { ReceiptQRCode } from './components/ReceiptQRCode.tsx';

function App() {
  const userId = 'GJJ1tRQDAxy9ABN0vMDs';
  const orderId = 'XlRbNgukJPtJx8NJpTTc';

  return (
    <div style={{ display: 'flex', justifyContent: 'center', marginTop: '2rem' }}>
      <ReceiptQRCode userId={userId} orderId={orderId} />
    </div>
  );
}

export default App;
