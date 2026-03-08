import streamlit as st
import pandas as pd
import fitz  # PyMuPDF
import os
import io
import time
import json
import re
import requests
import concurrent.futures
from dotenv import load_dotenv
from PIL import Image
from google import genai
from google.genai import types

# Load environment variables securely
load_dotenv()

# --- SECURITY GATE ---
def check_password():
    """Returns `True` if the user had the correct password."""
    def password_entered():
        if st.session_state["password"] == "JEKWbharThb9wMK": # Change this to your secret demo password
            st.session_state["password_correct"] = True
            del st.session_state["password"]  # don't store password
        else:
            st.session_state["password_correct"] = False

    if "password_correct" not in st.session_state:
        # First run, show input for password.
        st.text_input("Demo Access Password", type="password", on_change=password_entered, key="password")
        return False
    elif not st.session_state["password_correct"]:
        # Password incorrect, show input + error.
        st.text_input("Demo Access Password", type="password", on_change=password_entered, key="password")
        st.error("😕 Password incorrect")
        return False
    else:
        # Password correct.
        return True

if not check_password():
    st.stop()  # Do not run the rest of the app if password is wrong
# --------------------

# --- LIVE MOUSER API SOURCING ENGINE ---

def check_mouser_inventory(mpn):
    """
    Hits the live Mouser API for component pricing and availability.
    """
    api_key = os.getenv("MOUSER_API_KEY")
    url = "https://api.mouser.com/api/v1/search/partnumber"
    
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    payload = {
        "SearchByPartRequest": {
            "mouserPartNumber": mpn,
            "partSearchOptions": ""
        }
    }
    
    try:
        response = requests.post(f"{url}?apiKey={api_key}", json=payload, headers=headers)
        if response.status_code == 200:
            data = response.json()
            parts = data.get("SearchResults", {}).get("Parts", [])
            
            if parts:
                best_match = parts[0]
                price_breaks = best_match.get("PriceBreaks", [])
                
                price = "N/A"
                if price_breaks:
                    raw_price = price_breaks[0].get("Price", "N/A")
                    price = re.sub(r'[^\d.]', '', raw_price) if raw_price != "N/A" else "N/A"
                
                return {
                    "price": price,
                    "stock": best_match.get("Availability", "0"),
                    "lead_time": best_match.get("LeadTime", "Unknown")
                }
        return {"price": "N/A", "stock": "Not Found", "lead_time": "N/A"}
    except Exception:
        return {"price": "Error", "stock": "Error", "lead_time": "Error"}


# --- AI PROCESSING FUNCTIONS ---

def get_chat_response(messages):
    """
    Handles the conversational context gathering agent using the stable 2.5-flash model.
    """
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    
    system_instruction = """
    You are Strenth.ai's onboarding engineering agent. Your goal is to converse with the user and gather context for a DFM and BOM analysis.
    You need to understand:
    1. What the product is.
    2. Its applications.
    3. Target monthly volume (recurring or one-time).
    4. Target Price (recurring or one-time).
    5. Operating environment.
    6. Lead time expectations.
    7. Current problems or concerns (optional).
    8. Certifications required (optional).
    
    Ask 1 or 2 questions at a time in a friendly, concise, professional tone. 
    Once you have gathered sufficient information across these points, you MUST conclude the conversation by saying exactly: "Thank you, I have everything I need. Processing your files now..." 
    IMMEDIATELY followed by a JSON block containing the summarized data. 
    Format the JSON exactly like this:
    ```json
    {
        "product": "...",
        "applications": "...",
        "volume": "...",
        "price": "...",
        "environment": "...",
        "time": "...",
        "problems": "...",
        "certifications": "..."
    }
    ```
    """
    
    formatted_messages = [{"role": m["role"], "parts": [{"text": m["content"]}]} for m in messages]
    
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=formatted_messages,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.3
            )
        )
        return response.text
    except Exception as e:
        return f"Error connecting to agent: {str(e)}"

def process_schematic_vision(pdf_images, constraints):
    """
    Multimodal AI Vision Check using the gathered context.
    """
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    
    pil_images = []
    for img_bytes in pdf_images:
        image = Image.open(io.BytesIO(img_bytes))
        pil_images.append(image)
        
    vision_prompt = f"""
    You are a Senior Hardware Review Engineer. Review the attached schematic pages.
    
    Project Context:
    - Product: {constraints.get('product', 'Unknown')}
    - Environment: {constraints.get('environment', 'Unknown')}
    - Applications: {constraints.get('applications', 'Unknown')}
    - Current Problems: {constraints.get('problems', 'None stated')}
    
    Please analyze and report on:
    1. Missing decoupling capacitors on high-speed lines or major ICs.
    2. Incorrect pull-up resistor values on communication buses.
    3. General power tree risks, particularly considering the {constraints.get('environment', 'target')} environment.
    
    Format your output in clean Markdown. Be highly specific and reference designators visible in the schematic.
    """
    
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=[vision_prompt] + pil_images
        )
        return response.text
    except Exception as e:
        return f"❌ Vision Analysis Failed: {str(e)}"

def process_bom_inventory(bom_json_str, constraints):
    """
    Hits the live Mouser API safely with Caching and Rate Limiting.
    """
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    df = pd.read_json(io.StringIO(bom_json_str))
    
    mpn_col = next((col for col in df.columns if 'mpn' in col.lower() or 'part' in col.lower() or 'mfg' in col.lower()), None)
    
    enriched_rows = []
    mouser_cache = {} 
    
    for index, row in df.iterrows():
        mpn = str(row[mpn_col]).strip().upper() if mpn_col else ""
        
        if mpn and mpn != 'NAN':
            if mpn in mouser_cache:
                sourcing_data = mouser_cache[mpn]
            else:
                sourcing_data = check_mouser_inventory(mpn)
                mouser_cache[mpn] = sourcing_data
                time.sleep(1.5) # Rate limiting to prevent 503s
        else:
            sourcing_data = {"price": "N/A", "stock": "N/A", "lead_time": "N/A"}
            
        row['Live_Price_USD'] = sourcing_data['price']
        row['Live_Stock'] = sourcing_data['stock']
        row['Live_Lead_Time'] = sourcing_data['lead_time']
        row['AI_Status'] = 'Pending Review'
        enriched_rows.append(row)

    enriched_df = pd.DataFrame(enriched_rows)
    enriched_bom_json = enriched_df.to_json(orient="records")

    bom_prompt = f"""
    You are a Supply Chain and Hardware Sourcing Expert.
    Analyze the Enriched Bill of Materials (BOM) below, which contains live Mouser API data.
    
    Project Context:
    - Product: {constraints.get('product', 'Unknown')}
    - Target Volume: {constraints.get('volume', 'Unknown')}
    - Certifications Needed: {constraints.get('certifications', 'Unknown')}
    - Stated Problems: {constraints.get('problems', 'None')}
    
    1. Identify high-risk components (zero stock, long lead times).
    2. Suggest specific drop-in alternatives for problematic parts.
    3. Assess the feasibility of manufacturing at the requested volume based on the stock levels shown.
    
    Provide your risk analysis in clean Markdown.
    
    Enriched BOM JSON:
    {enriched_bom_json}
    """
    
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=bom_prompt
        )
        enriched_df['AI_Status'] = 'Reviewed - See Strenth.ai Report'
        final_json = enriched_df.to_json(orient="records")
        return response.text, final_json
    except Exception as e:
        return f"❌ BOM Analysis Failed: {str(e)}", enriched_bom_json


# --- MAIN STATE MACHINE ---

def main():
    st.set_page_config(page_title="Strenth.ai DFM Agent", layout="wide")
    
    if 'state' not in st.session_state:
        st.session_state.state = 'UPLOAD'
        st.session_state.messages = []
        st.session_state.constraints = {}

    st.title("Strenth.ai Sourcing & DFM Agent - V1")
    st.markdown("Automated BOM validation and AI-driven schematic risk assessment.")
    st.divider()

    # ==========================================
    # STATE: UPLOAD
    # ==========================================
    if st.session_state.state == 'UPLOAD':
        st.subheader("1. Upload Architecture Files")
        bom_file = st.file_uploader("Upload BOM (Excel)", type=["xlsx", "xls"])
        sch_file = st.file_uploader("Upload Schematic (PDF)", type=["pdf"])
        
        if st.button("Proceed to Context Gathering", type="primary"):
            if not bom_file or not sch_file:
                st.error("Please upload both a BOM and a Schematic to proceed.")
            else:
                st.session_state.bom_file = bom_file
                st.session_state.sch_file = sch_file
                st.session_state.messages.append({
                    "role": "model", 
                    "content": "Hello! I'm your Strenth.ai engineering assistant. To give you the best DFM and sourcing analysis, I need a little context. What kind of product are we building, and what are its main applications?"
                })
                st.session_state.state = 'CONTEXT_GATHERING'
                st.rerun()

    # ==========================================
    # STATE: CONTEXT_GATHERING
    # ==========================================
    elif st.session_state.state == 'CONTEXT_GATHERING':
        st.subheader("2. Project Context")
        
        # 1. Render Chat History safely
        for msg in st.session_state.messages:
            if msg["role"] == "user":
                st.markdown(f"""
                    <div style="display: flex; justify-content: flex-end; margin-bottom: 15px;">
                        <div style="background-color: #007AFF; color: white; padding: 12px 16px; border-radius: 18px 18px 4px 18px; max-width: 75%; font-family: sans-serif; box-shadow: 0px 2px 5px rgba(0,0,0,0.1);">
                            {msg["content"]}
                        </div>
                    </div>
                """, unsafe_allow_html=True)
            else:
                display_text = re.sub(r'```json\n.*?\n```', '', msg["content"], flags=re.DOTALL).strip()
                if display_text:
                    st.markdown(f"""
                        <div style="display: flex; justify-content: flex-start; margin-bottom: 15px;">
                            <div style="background-color: #F1F1F2; color: black; padding: 12px 16px; border-radius: 18px 18px 18px 4px; max-width: 75%; font-family: sans-serif; border: 1px solid #E5E5EA;">
                                <strong>🤖 Scout </strong><br><br>
                                {display_text}
                            </div>
                        </div>
                    """, unsafe_allow_html=True)

        # 2. Chat Input
        if prompt := st.chat_input("Type your response here..."):
            st.session_state.messages.append({"role": "user", "content": prompt})
            
            # Instantly draw user bubble before locking up
            st.markdown(f"""
                <div style="display: flex; justify-content: flex-end; margin-bottom: 15px;">
                    <div style="background-color: #007AFF; color: white; padding: 12px 16px; border-radius: 18px 18px 4px 18px; max-width: 75%; font-family: sans-serif; box-shadow: 0px 2px 5px rgba(0,0,0,0.1);">
                        {prompt}
                    </div>
                </div>
            """, unsafe_allow_html=True)

            with st.spinner("Thinking..."):
                ai_response = get_chat_response(st.session_state.messages)
                json_match = re.search(r'```json\s*(\{.*?\})\s*```', ai_response, re.DOTALL)
                
                if json_match:
                    try:
                        st.session_state.constraints = json.loads(json_match.group(1))
                        st.session_state.messages.append({"role": "model", "content": "Thank you, I have everything I need. Processing your files now..."})
                        st.session_state.state = 'ANALYSIS'
                        st.rerun()
                    except json.JSONDecodeError:
                        st.session_state.messages.append({"role": "model", "content": ai_response})
                        st.rerun()
                else:
                    st.session_state.messages.append({"role": "model", "content": ai_response})
                    st.rerun()

    # ==========================================
    # STATE: ANALYSIS
    # ==========================================
    elif st.session_state.state == 'ANALYSIS':
        st.subheader("2. Project Context")
        
        # Keep chat on screen
        for msg in st.session_state.messages:
            if msg["role"] == "user":
                st.markdown(f"""
                    <div style="display: flex; justify-content: flex-end; margin-bottom: 15px;">
                        <div style="background-color: #007AFF; color: white; padding: 12px 16px; border-radius: 18px 18px 4px 18px; max-width: 75%; font-family: sans-serif; box-shadow: 0px 2px 5px rgba(0,0,0,0.1);">
                            {msg["content"]}
                        </div>
                    </div>
                """, unsafe_allow_html=True)
            else:
                display_text = re.sub(r'```json\n.*?\n```', '', msg["content"], flags=re.DOTALL).strip()
                if display_text:
                    st.markdown(f"""
                        <div style="display: flex; justify-content: flex-start; margin-bottom: 15px;">
                            <div style="background-color: #F1F1F2; color: black; padding: 12px 16px; border-radius: 18px 18px 18px 4px; max-width: 75%; font-family: sans-serif; border: 1px solid #E5E5EA;">
                                <strong>🤖 Scout </strong><br><br>
                                {display_text}
                            </div>
                        </div>
                    """, unsafe_allow_html=True)

        # Container for animated status
        status_placeholder = st.empty()
        
        # In-memory parsing logic (moved here so chat doesn't disappear)
        df = pd.read_excel(st.session_state.bom_file)
        st.session_state.bom_json = df.to_json(orient="records")
        
        pdf_bytes = st.session_state.sch_file.read()
        pdf_document = fitz.open(stream=pdf_bytes, filetype="pdf")
        
        schematic_images = []
        for page_num in range(len(pdf_document)):
            page = pdf_document.load_page(page_num)
            pix = page.get_pixmap(dpi=150) 
            schematic_images.append(pix.tobytes("jpeg")) 
        st.session_state.sch_images = schematic_images

        # Fire concurrent threads
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future_bom = executor.submit(
                process_bom_inventory, 
                st.session_state.bom_json, 
                st.session_state.constraints
            )
            future_vision = executor.submit(
                process_schematic_vision, 
                st.session_state.sch_images, 
                st.session_state.constraints
            )
            
            status_messages = [
                "Calling AI sourcing agent",
                "Running DFM & Architecture checks",
                "Fetching best prices and lead time"
            ]
            dots = ["", ".", "..", "..."]
            
            i = 0
            msg_index = 0
            
            # Animate the chat bubble
            while not (future_bom.done() and future_vision.done()):
                current_text = f"{status_messages[msg_index % len(status_messages)]}{dots[i % len(dots)]}"
                status_placeholder.markdown(f"""
                    <div style="display: flex; justify-content: flex-start; margin-bottom: 15px;">
                        <div style="background-color: #F1F1F2; color: black; padding: 12px 16px; border-radius: 18px 18px 18px 4px; max-width: 75%; font-family: sans-serif; border: 1px solid #E5E5EA; border-left: 4px solid #007AFF;">
                            <strong>🤖 Scout</strong><br><br>
                            <em>⚙️ {current_text}</em>
                        </div>
                    </div>
                """, unsafe_allow_html=True)
                
                time.sleep(0.4) 
                i += 1
                if i % 8 == 0: 
                    msg_index += 1
            
            bom_report, optimized_bom_json = future_bom.result()
            vision_report = future_vision.result()
        
        st.session_state.bom_report = bom_report
        st.session_state.vision_report = vision_report
        st.session_state.optimized_bom_json = optimized_bom_json
        st.session_state.state = 'REPORT_GENERATION'
        st.rerun()

    # ==========================================
    # STATE: REPORT_GENERATION & EXPORT
    # ==========================================
    elif st.session_state.state == 'REPORT_GENERATION':
        st.success("Analysis Complete!")
        
        with st.expander("View Project Context Used", expanded=False):
            st.json(st.session_state.constraints)

        st.markdown("## 📊 Live Supply Chain & Sourcing Analysis")
        st.markdown(st.session_state.bom_report)
        st.divider()
        st.markdown("## 👁️ Schematic Architecture Review")
        st.markdown(st.session_state.vision_report)
        st.divider()
        
        optimized_df = pd.read_json(io.StringIO(st.session_state.optimized_bom_json))
        csv_data = optimized_df.to_csv(index=False).encode('utf-8')
        
        context_str = "\n".join([f"- **{k.capitalize()}**: {v}" for k, v in st.session_state.constraints.items()])
        combined_report = f"""# Strenth.ai DFM & Sourcing Report
        
## 📌 Project Context
{context_str}

---

## 📊 Live Supply Chain & Sourcing Analysis
{st.session_state.bom_report}

---

## 👁️ Schematic Architecture Review
{st.session_state.vision_report}
"""
        
        col1, col2, col3 = st.columns(3)
        with col1:
            st.download_button(
                label="📥 Download Optimized BOM (CSV)",
                data=csv_data,
                file_name='optimized_bom_strenthai.csv',
                mime='text/csv',
                use_container_width=True
            )
        with col2:
            st.download_button(
                label="📄 Download Full AI Report (MD)",
                data=combined_report,
                file_name='strenthai_dfm_report.md',
                mime='text/markdown',
                use_container_width=True
            )
        with col3:
            if st.button("Analyze Another Project", use_container_width=True):
                for key in list(st.session_state.keys()):
                    del st.session_state[key]
                st.session_state.state = 'UPLOAD'
                st.session_state.messages = []
                st.session_state.constraints = {}
                st.rerun()

if __name__ == "__main__":
    main()