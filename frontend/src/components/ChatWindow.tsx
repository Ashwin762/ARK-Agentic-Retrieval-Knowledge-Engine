import React, { useEffect, useRef } from 'react';
import { ChatMessage } from '../types/chat';
import { PlanSelection } from '../types/approval';
import { MessageBubble } from './MessageBubble';

interface ChatWindowProps {
  messages: ChatMessage[];
  isLoading: boolean;
  onSuggestionClick?: (prompt: string) => void;
  onApproveInline?: (messageId: string, approvalId: string, reason?: string, selection?: PlanSelection) => Promise<void>;
  onDenyInline?: (messageId: string, approvalId: string, reason?: string) => Promise<void>;
  onRetry?: (messageId: string) => void;
  onRewind?: (taskId: string) => void;
  onResend?: (text: string, shown: string) => void;
}

export const ChatWindow: React.FC<ChatWindowProps> = ({
  messages,
  isLoading,
  onSuggestionClick,
  onApproveInline,
  onDenyInline,
  onRetry,
  onRewind,
  onResend,
}) => {
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, isLoading]);

  const suggestions = [
    "What are the main findings in our active document?",
    "Search the web for recent advances in reasoning agents",
    "Explain how Reciprocal Rank Fusion works in hybrid RAG",
    "Analyze the sales trends from the uploaded CSV dataset",
  ];

  return (
    <div className="chat-window">
      {messages.length === 0 ? (
        <div className="empty-state">
          <div className="empty-icon">🧠</div>
          <h2>Welcome to ARK</h2>
          <p className="empty-subtitle">
            Agentic Retrieval &amp; Knowledge Engine — unified multi-modal reasoning with real-time trace streaming.
          </p>
          <div className="suggestions-grid">
            {suggestions.map((s, i) => (
              <button
                key={i}
                type="button"
                className="suggestion-card"
                onClick={() => onSuggestionClick && onSuggestionClick(s)}
              >
                {s}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="messages-list">
          {messages.map((msg) => (
            <MessageBubble
              key={msg.id}
              message={msg}
              onApproveInline={onApproveInline}
              onDenyInline={onDenyInline}
              onRetry={onRetry}
              onRewind={onRewind}
              onResend={onResend}
            />
          ))}

          <div ref={bottomRef} />
        </div>
      )}
    </div>
  );
};
