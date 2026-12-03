/* Mount the copied device page without app boot, login, or live transports. */
function InstructionPrototypeApp(){
  const location=React.useMemo(()=>{
    const records=instructionPrototype.records().filter(record=>record.desired_status!=='removed');
    const record=records.find(record=>record.teaching_id==='welcome_show') || records[0];
    const id=record?.definition?.steps?.[0]?.transition_ids?.[0];
    return record && id ? {unit_id:'go2',teaching_id:record.teaching_id,id} : null;
  },[]);
  return <div className="device-page-route instruction-prototype-page"><Go2InstructionPage unitId="go2" device={instructionPrototype.card}
    liveState={{state:instructionPrototype.state}} actor="admin" sessionId="instruction-prototype"
    trainingLocation={location} onBack={()=>{window.location.href='index.html';}}/></div>;
}
ReactDOM.createRoot(document.getElementById('root')).render(<InstructionPrototypeApp/>);
