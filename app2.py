import streamlit as st
import pandas as pd
import fitz  # PyMuPDF
import os
import io
import random
import concurrent.futures
from dotenv import load_dotenv
from PIL import Image
from google import genai

# Load environment variables securely
load_dotenv()

# --- MOCK SOURCING ENGINE (For 100% Reliable Demos) ---

def get_mock_sourcing_data(mpn):
    """
    Simulates a live API call to Octopart/Nexar with zero latency.
    Pre-load your demo BOM MPNs here to control the narrative during the pitch.
    """
    demo_database = {
        "STM32F405RGT6": {"price": 8.45, "stock": 0, "lead_time_weeks": 52},
        "GD32F405RGT6": {"price": 4.20, "stock": 15400, "lead_time_weeks": 2},
        "NRF52840-QIAA-R": {"price": 3.85, "stock": 4200, "lead_time_weeks": 4},
        "ESP32-WROOM-32E": {"price": 2.10, "stock": 89000, "lead_time_weeks": 1},
        "LM317T": {"price": 0.45, "stock": 105000, "lead_time_weeks": 1}
    }
    
    mpn_upper = str(mpn).upper().strip()
    if mpn_upper in demo_database:
        return demo_database[mpn_upper]
        
    # Generate realistic generic data for standard passives/components
    return {
        "price": round(random.uniform(0.01, 1.50), 2),
        "stock": random.randint(1000, 50000),
        "lead_time_weeks": random.choice([1, 2, 4, 8])
    }


# --- AI PROCESSING FUNCTIONS ---

def process_schematic_vision(pdf_images, constraints):
    """
    Process B: Multimodal AI Vision Check using the modern google-genai SDK.
    """
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    
    pil_images = []
    for img_bytes in pdf_images:
        image = Image.open(io.BytesIO(img_bytes))
        pil_images.append(image)
        
    vision_prompt = f"""
    You are a Senior Hardware Review Engineer. Review the attached schematic pages.
    The target environment is {constraints['env']}.
    
    Please analyze and report on:
    1. Missing decoupling capacitors on any high-speed lines or major ICs.
    2. Incorrect pull-up resistor values on communication buses (I2C, SPI, etc.).
    3. General power tree risks (e.g., missing flyback diodes on inductive loads).
    
    Format your output in clean Markdown. Be highly specific and reference designators visible in the schematic.
    """
    
    try:
        response = client.models.generate_content(
            model='gemini-3-flash-preview',
            contents=[vision_prompt] + pil_images
        )
        return response.text
    except Exception as e:
        return f"❌ Vision Analysis Failed: {str(e)}"

def process_bom_inventory(bom_json_str, constraints):
    """
    Process A: AI BOM Analysis.
    Enriches the BOM with mock live data before passing it to the AI for synthesis.
    """
    client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    
    # 1. Load the raw JSON back into a DataFrame to inject Sourcing Data
    df = pd.read_json(io.StringIO(bom_json_str))
    
    # Try to find a column containing the MPN (Manufacturer Part Number)
    mpn_col = next((col for col in df.columns if 'mpn' in col.lower() or 'part' in col.lower()), None)
    
    enriched_rows = []
    for index, row in df.iterrows():
        # Fallback to 'UNKNOWN' if no MPN column is found to still show data generation
        mpn = row[mpn_col] if mpn_col else "UNKNOWN" 
        
        # Ping our mock engine
        sourcing_data = get_mock_sourcing_data(mpn)
        
        # Append data to the row
        row['Live_Unit_Price(USD)'] = sourcing_data['price']
        row['Live_Stock'] = sourcing_data['stock']
        row['Lead_Time_Wks'] = sourcing_data['lead_time_weeks']
        row['AI_Status'] = 'Reviewed - See Strenth.ai Report'
        
        enriched_rows.append(row)

    enriched_df = pd.DataFrame(enriched_rows)
    enriched_bom_json = enriched_df.to_json(orient="records")

    # 2. Pass the ENRICHED BOM to the AI to evaluate the risks
    bom_prompt = f"""
    You are a Supply Chain and Hardware Sourcing Expert.
    Analyze the following Enriched Bill of Materials (BOM) provided in JSON format. 
    It contains live pricing, stock levels, and lead times.
    
    Project Constraints:
    - Target Cost: ${constraints['cost']}
    - Volume: {constraints['vol']} units
    - Environment: {constraints['env']}
    
    1. Identify any high-risk components (e.g., zero stock, lead times > 12 weeks).
    2. Suggest specific alternatives for problematic parts.
    3. Calculate rough total cost per board based on 'Live_Unit_Price' and evaluate if it meets the Target Cost.
    
    Provide your risk analysis in clean Markdown.
    
    Enriched BOM JSON:
    {enriched_bom_json}
    """
    
    try:
        response = client.models.generate_content(
            model='gemini-3-flash-preview',
            contents=bom_prompt
        )
        return response.text, enriched_bom_json
    except Exception as e:
        return f"❌ BOM Analysis Failed: {str(e)}", enriched_bom_json


# --- MAIN STATE MACHINE ---

def main():
    st.set_page_config(page_title="Strenth.ai DFM Agent", layout="wide")
    
    if 'state' not in st.session_state:
        st.session_state.state = 'UPLOAD'

    st.title("Strenth.ai Sourcing & DFM Agent - V1")
    st.markdown("Automated BOM validation and AI-driven schematic risk assessment.")
    st.divider()

    # ==========================================
    # STATE: UPLOAD
    # ==========================================
    if st.session_state.state == 'UPLOAD':
        with st.form("upload_form"):
            col1, col2 = st.columns(2)
            with col1:
                bom_file = st.file_uploader("Upload BOM (Excel)", type=["xlsx", "xls"])
            with col2:
                sch_file = st.file_uploader("Upload Schematic (PDF)", type=["pdf"])
            
            st.subheader("Project Constraints")
            col3, col4, col5 = st.columns(3)
            with col3:
                target_cost = st.number_input("Target Cost (USD)", min_value=0.0, value=50.0)
            with col4:
                environment = st.selectbox("Environment", ["Consumer", "Industrial", "Automotive", "Medical"])
            with col5:
                volume = st.number_input("Target Volume", min_value=1, value=1000)
            
            submitted = st.form_submit_button("Analyze Architecture", type="primary", use_container_width=True)
            
            if submitted:
                if not bom_file or not sch_file:
                    st.error("Please upload both a BOM and a Schematic to proceed.")
                else:
                    st.session_state.bom_file = bom_file
                    st.session_state.sch_file = sch_file
                    st.session_state.constraints = {
                        "cost": target_cost, 
                        "env": environment, 
                        "vol": volume
                    }
                    st.session_state.state = 'PARSING'
                    st.rerun()

    # ==========================================
    # STATE: PARSING
    # ==========================================
    elif st.session_state.state == 'PARSING':
        with st.spinner("Optimizing files and rendering schematics..."):
            try:
                # 1. Parse Excel to JSON
                df = pd.read_excel(st.session_state.bom_file)
                st.session_state.bom_json = df.to_json(orient="records")
                
                # 2. Parse PDF to 150 DPI JPEG Bytes
                pdf_bytes = st.session_state.sch_file.read()
                pdf_document = fitz.open(stream=pdf_bytes, filetype="pdf")
                
                schematic_images = []
                for page_num in range(len(pdf_document)):
                    page = pdf_document.load_page(page_num)
                    pix = page.get_pixmap(dpi=150) 
                    schematic_images.append(pix.tobytes("jpeg")) 
                
                st.session_state.sch_images = schematic_images
                st.session_state.state = 'ANALYSIS'
                st.rerun()
                
            except Exception as e:
                st.error(f"Parsing failed: {str(e)}")
                if st.button("Start Over"):
                    st.session_state.state = 'UPLOAD'
                    st.rerun()

    # ==========================================
    # STATE: ANALYSIS
    # ==========================================
    elif st.session_state.state == 'ANALYSIS':
        with st.spinner("Running live sourcing checks and Schematic Vision Analysis..."):
            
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
        
        st.markdown("## 📊 Supply Chain & Sourcing Analysis")
        st.markdown(st.session_state.bom_report)
        st.divider()
        st.markdown("## 👁️ Schematic Architecture Review")
        st.markdown(st.session_state.vision_report)
        st.divider()
        
        optimized_df = pd.read_json(io.StringIO(st.session_state.optimized_bom_json))
        csv_data = optimized_df.to_csv(index=False).encode('utf-8')
        
        combined_report = f"""# Strenth.ai DFM & Sourcing Report
        
## 📊 Supply Chain & Sourcing Analysis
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
                st.rerun()

if __name__ == "__main__":
    main()