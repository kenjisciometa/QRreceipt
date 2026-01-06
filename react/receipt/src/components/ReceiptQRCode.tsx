// src/components/ReceiptQRCode.tsx
import React from 'react';
import QRCode from 'react-qr-code';

type Props = {
  userId: string;
  orderId: string;
};

export const ReceiptQRCode: React.FC<Props> = ({ userId, orderId }) => {
  // ここは必ず Flask サーバーの IP:port を指定
  const baseUrl = "http://192.168.199.127:9000";
  const receiptUrl = `${baseUrl}/api/receipt?userId=${encodeURIComponent(userId)}&orderId=${encodeURIComponent(orderId)}`;

  return (
    <div
      style={{
        padding: 16,
        background: '#fff',
        display: 'inline-block',
        borderRadius: 8,
        textAlign: 'center',
      }}
    >
      <QRCode value={receiptUrl} size={200} level="M" />
      <p style={{ marginTop: 8, fontSize: 14, color: '#555' }}>
        Scan the QR<br />
        to open the receipt
      </p>
    </div>
  );
};
