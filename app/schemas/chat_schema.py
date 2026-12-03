from pydantic import BaseModel, Field

#khai báo đầy đủ các field cho cả ChatRequest và ChatReponse với Pydantic Field(...)
class ChatRequest(BaseModel):
    user_id: str = Field(..., min_length=1, description="ID định danh người dùng")
    message: str = Field(..., min_length=2, max_length=1000, description="Nội dung yêu cầu")
    category: str | None = Field(default=None, description="Danh mục nội dung cần truy xuất (nếu có)")



class ChatResponse(BaseModel):
    reply: str = Field(..., description="Nội dung phản hồi từ hệ thống")
    sources: list[str] = Field(
        default_factory=list, description="Danh sách nguồn được trích dẫn"
    )
    disclaimer: str = Field(
        default="", description="Thông báo hoặc lưu ý do profile hiện tại cung cấp"
    )
    recommended_dosage: str | None = Field(
        default=None,
        description="Trường tương thích ngược, chỉ có giá trị nếu profile hiện tại hỗ trợ",
    )
    urgency_flag: bool = Field(default=False)
    is_mock: bool = Field(default=False)

    