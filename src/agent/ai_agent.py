"""
AI Agent - OPTIMIZED: 700 tokens/msg (was 3200)
UPDATED: Multi-model fallback with 401 handling (NO LOGIC LOSS)
"""

import json
import requests
from typing import Dict, List, Optional, Any
from datetime import datetime
import time

from config.config import (
    OPENROUTER_API_KEY, OPENROUTER_API_URL, OPENROUTER_MODEL,
    MAX_TOKENS, TEMPERATURE, MODEL_PRIORITY_LIST
)
from src.agent.tools import tool_executor
from src.database.database import db_manager


OPTIMIZED_PROMPT = """You are a customer support AI. Help with orders, returns, replacements, and tracking.

RULES:
1. Use ONLY context provided
2. Be concise
3. Never invent information
4. Ask for order ID if needed"""


class SimpleCache:
    def __init__(self, ttl=300):
        self.cache = {}
        self.ttl = ttl
    
    def get(self, key: str) -> Optional[Any]:
        if key in self.cache:
            value, timestamp = self.cache[key]
            if time.time() - timestamp < self.ttl:
                return value
            del self.cache[key]
        return None
    
    def set(self, key: str, value: Any):
        self.cache[key] = (value, time.time())
    
    def clear(self):
        self.cache.clear()


class CustomerSupportAgent:
    def __init__(self):
        self.api_key = OPENROUTER_API_KEY
        self.api_url = f"{OPENROUTER_API_URL}/chat/completions"

        # 🔥 NEW: Model list instead of single model
        self.models = MODEL_PRIORITY_LIST
        self.current_model_index = 0

        self.api_available = bool(self.api_key and "sk-or-" in self.api_key)

        if self.api_available:
            print(f"✓ API configured with {len(self.models)} models")
        else:
            print("⚠ API not configured")

        self.max_tokens = min(MAX_TOKENS, 800)
        self.temperature = TEMPERATURE

        self.conversation_history: Dict[str, List[Dict]] = {}
        self.session_context: Dict[str, Dict] = {}
        self.cache = SimpleCache(ttl=300)

        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.message_count = 0


    def initialize_session(self, session_id: str, user_id: str = None) -> Dict:
        self.conversation_history[session_id] = []
        self.session_context[session_id] = {
            "user_id": user_id,
            "session_id": session_id,
            "started_at": datetime.utcnow().isoformat()
        }
        return {"status": "initialized", "session_id": session_id}


    def set_selected_order(self, session_id: str, order_id: str):
        if session_id in self.session_context:
            self.session_context[session_id]["selected_order_id"] = order_id


    def chat(self, session_id: str, user_message: str, user_id: str = None, 
             image_analysis: Dict = None, selected_order_id: str = None) -> Dict:
        
        if session_id not in self.conversation_history:
            self.initialize_session(session_id, user_id)
        
        if user_id:
            self.session_context[session_id]["user_id"] = user_id
        if selected_order_id:
            self.session_context[session_id]["selected_order_id"] = selected_order_id
        
        context_message = user_message
        if image_analysis:
            context_message += f"\n[Image: {image_analysis.get('category', 'unknown')} {int(image_analysis.get('confidence', 0)*100)}%]"
        
        self.conversation_history[session_id].append({"role": "user", "content": context_message})
        messages = self._prepare_optimized_messages(session_id)
        
        if self.api_available:
            response = self._call_api(messages, session_id)
        else:
            response = self._fallback_response(user_message, session_id)
        
        self.conversation_history[session_id].append({"role": "assistant", "content": response["message"]})
        self._save_chat(session_id, user_message, response["message"])
        return response


    def _prepare_optimized_messages(self, session_id: str) -> List[Dict]:
        context = self.session_context.get(session_id, {})
        user_id = context.get("user_id")
        order_id = context.get("selected_order_id")
        system_parts = [OPTIMIZED_PROMPT]
        
        if order_id:
            cache_key = f"order:{order_id}"
            order = self.cache.get(cache_key)
            if not order:
                order = db_manager.get_order_by_id(order_id)
                if order:
                    self.cache.set(cache_key, order)
            
            if order:
                system_parts.append(
                    f"\nORDER: {order.get('order_id')} | "
                    f"Product: {order.get('product_name', 'N/A')} | "
                    f"Status: {order.get('status', 'N/A')} | "
                    f"Price: {order.get('price', 'N/A')}"
                )
                
                category = order.get('category')
                if category:
                    cache_key = f"policy:{category}"
                    policy = self.cache.get(cache_key)
                    if not policy:
                        policy = db_manager.get_policy_by_category(category)
                        if policy:
                            self.cache.set(cache_key, policy)
                    
                    if policy:
                        system_parts.append(
                            f"\nPOLICY: Return {policy.get('return_window_days', 30)}d | "
                            f"Replace {policy.get('replacement_window_days', 7)}d"
                        )
        elif user_id:
            system_parts.append(f"\nUSER: {user_id} (has orders)")
        
        system_content = "".join(system_parts)
        messages = [{"role": "system", "content": system_content}]
        history = self.conversation_history.get(session_id, [])
        
        if len(history) <= 4:
            messages.extend(history)
        else:
            messages.append(history[0])
            middle = history[1:-3]
            if middle:
                summary = self._compress_history(middle)
                messages.append({"role": "system", "content": f"[Previous: {summary}]"})
            messages.extend(history[-3:])
        
        return messages


    def _compress_history(self, messages: List[Dict]) -> str:
        all_text = " ".join([m.get("content", "")[:100] for m in messages]).lower()
        topics = []
        if "return" in all_text or "refund" in all_text:
            topics.append("return")
        if "replace" in all_text or "damage" in all_text:
            topics.append("replace")
        if "track" in all_text:
            topics.append("track")
        if "image" in all_text:
            topics.append("image")
        return ", ".join(topics) if topics else "inquiry"


    # 🔥 UPDATED CORE LOGIC
    def _call_api(self, messages: List[Dict], session_id: str) -> Dict:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost:5000",
            "X-Title": "Customer Support"
        }

        estimated_input = sum(len(m.get("content", "")) // 4 for m in messages)
        self.total_input_tokens += estimated_input
        self.message_count += 1

        # 🔁 Try all models
        for _ in range(len(self.models)):

            model = self.models[self.current_model_index]

            payload = {
                "model": model,
                "messages": messages,
                "max_tokens": self.max_tokens,
                "temperature": self.temperature
            }

            try:
                response = requests.post(self.api_url, headers=headers, json=payload, timeout=60)

                if response.status_code == 200:
                    print(f"✅ Using model: {model}")
                    result = response.json()
                    assistant_message = result.get("choices", [{}])[0].get("message", {}).get("content", "")

                    self.total_output_tokens += len(assistant_message) // 4

                    if assistant_message:
                        actions = self._process_actions(assistant_message, session_id)
                        return {"message": assistant_message, "actions": actions}

                elif response.status_code == 401:
                    print(f"❌ 401 → Switching model: {model}")
                    self.current_model_index = (self.current_model_index + 1) % len(self.models)
                    continue

                else:
                    print(f"⚠️ Error {response.status_code} on {model}")
                    self.current_model_index = (self.current_model_index + 1) % len(self.models)
                    continue

            except Exception as e:
                print(f"❌ Exception on {model}: {e}")
                self.current_model_index = (self.current_model_index + 1) % len(self.models)
                continue

        # 🚫 All models failed → silent (your requirement)
        return {"message": "", "actions": []}


    def _process_actions(self, response: str, session_id: str) -> List[Dict]:
        actions = []
        response_lower = response.lower()
        if "pickup" in response_lower and "scheduled" in response_lower:
            actions.append({"tool": "pickup_mentioned", "status": "detected"})
        if "delivery" in response_lower and "scheduled" in response_lower:
            actions.append({"tool": "delivery_mentioned", "status": "detected"})
        return actions


    def _fallback_response(self, user_message: str, session_id: str) -> Dict:
        msg_lower = user_message.lower()
        context = self.session_context.get(session_id, {})
        user_id = context.get("user_id")

        if any(w in msg_lower for w in ["hi", "hello", "hey"]):
            return {"message": "Hello! How can I help?", "actions": []}

        if any(w in msg_lower for w in ["return", "refund"]):
            return {"message": "To return: provide Order ID, reason, and image.", "actions": []}

        if any(w in msg_lower for w in ["replace", "damaged"]):
            return {"message": "For replacement: provide Order ID and issue details.", "actions": []}

        if any(w in msg_lower for w in ["track", "shipping"]):
            return {"message": "Provide shipment ID to track.", "actions": []}

        return {"message": "I can help with orders, returns, replacements, and tracking.", "actions": []}


    def _save_chat(self, session_id: str, user_message: str, assistant_message: str):
        context = self.session_context.get(session_id, {})
        db_manager.save_chat_message({"session_id": session_id, "user_id": context.get("user_id"), "role": "user", "content": user_message})
        db_manager.save_chat_message({"session_id": session_id, "user_id": context.get("user_id"), "role": "assistant", "content": assistant_message})


    def clear_session(self, session_id: str):
        self.conversation_history.pop(session_id, None)
        self.session_context.pop(session_id, None)


support_agent = CustomerSupportAgent()